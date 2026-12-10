# ============================================================
# SectionOrienterCore.py  (stage 3: Section Orienter)
#
# Per-section orientation on top of stage 1: flip_h + rotation
# (degrees clockwise, any angle; 90-multiples are exact).
#   oriented = rotateCW(rot)( flipH(section) )   (same convention
#   as SectionPipelineProject slide orientation)
#
# Sources
#   project mode: a Section Cropper export folder (sections.csv);
#                 tags in project.json['orientation'][sec_id]
#   folder mode : any image folder; files grouped into sections by
#                 FileNameParser (channel token); tags in
#                 <folder>/orientation.json
# Output: a new folder mirroring the source tree, transformed files
# for tagged sections, copies for the rest.
# ============================================================

import os, re, csv, json, math, time, shutil, codecs

from ij           import IJ, ImagePlus, ImageStack, CompositeImage
from ij.io        import FileSaver
from ij.process   import ImageProcessor, ByteProcessor, ColorProcessor

import SectionPipelineProject as spp
import FileNameParser as fnp
from java.lang import Throwable
import OmePyramid as omp


IMG_EXT = ('.tif', '.tiff', '.jpg', '.jpeg', '.png')
TAGS_FILE = "orientation.json"
IDENTITY = {'rot': 0.0, 'flip_h': False, 'dx': 0, 'dy': 0}  # dx/dy: shift in output px, after rotation


def norm_rot(r):
    r = float(r) % 360.0
    if r > 180.0:
        r -= 360.0
    if abs(r) < 1e-9:
        r = 0.0
    return r


def is_identity(t):
    return (not t.get('flip_h') and norm_rot(t.get('rot', 0)) == 0.0
            and not t.get('dx') and not t.get('dy') and not has_erase(t)
            and not has_center(t))


def turns(t):
    """Flip, rotation, erasing or a snap center set (what a per-image
    export applies)."""
    return (bool(t.get('flip_h')) or norm_rot(t.get('rot', 0)) != 0.0 or has_erase(t)
            or has_center(t))


# ---- snap center (fork) --------------------------------------------
# t['center'] = {'w': W, 'h': H, 'x': x, 'y': y}: the middle of the two
# points of the last "Vertical orient" snap, in the section image's own
# pixels (before flip / rotation; W x H as for 'erase'). An own-box export
# is padded with the fill value on one side so that this point is on the
# vertical center line of the written image.

def has_center(t):
    c = t.get('center')
    return bool(c and c.get('w') and c.get('h'))


def clean_center(c):
    """A saved 'center' entry checked and converted to plain numbers, or None."""
    try:
        c = dict((k, float(c[k])) for k in ('w', 'h', 'x', 'y'))
        if c['w'] > 0 and c['h'] > 0:
            return c
    except Exception:
        pass
    return None


def mid_point(tags, w, h, box=None, e=None):
    """The snap center in the pixels of a w x h file of the section (or of
    its crop to box, from trim_box with the erase entry e), or None."""
    c = tags.get('center')
    if not has_center(tags):
        return None
    x, y = c['x'] * w / c['w'], c['y'] * h / c['h']
    if box:
        x -= math.floor(box[0] * w / float(e['w']))
        y -= math.floor(box[1] * h / float(e['h']))
    return x, y


def center_pad(mid, w, h, tags):
    """Columns to add to the own box of a w x h image (after flip and
    rotation) so that mid lands on its vertical center line: > 0 on the
    right, < 0 on the left."""
    if mid is None:
        return 0
    x, y = mid
    if tags.get('flip_h'):
        x = w - x
    a = math.radians(norm_rot(tags.get('rot', 0)))
    ux, uy = x - w / 2.0, y - h / 2.0
    return int(round(2 * (ux * math.cos(a) - uy * math.sin(a))))


def own_box_px(w, h, tags, box=None):
    """Size an own-box export writes for a w x h file: cropped to box
    (erasing), turned, padded to the snap center."""
    e = tags.get('erase')
    if box:
        x0, y0 = int(math.floor(box[0] * w / e['w'])), int(math.floor(box[1] * h / e['h']))
        cw = min(w, int(math.ceil(box[2] * w / e['w']))) - x0
        ch = min(h, int(math.ceil(box[3] * h / e['h']))) - y0
    else:
        cw, ch = w, h
    W, H = oriented_px(cw, ch, tags.get('rot', 0))
    return W + abs(center_pad(mid_point(tags, w, h, box, e), cw, ch, tags)), H


# ---- eraser (fork) -------------------------------------------------
# t['erase'] = {'w': W, 'h': H, 'strokes': [[d, x1, y1, x2, y2, ...], ...]}
# Brush strokes in the section image's own pixels (before flip / rotation;
# W x H = the image size they were drawn on, so a file of another size
# is scaled to match), d = brush diameter. The export fills them with
# the fill value before orienting.

def has_erase(t):
    e = t.get('erase')
    return bool(e and e.get('strokes'))


def erase_count(t):
    return len(t['erase']['strokes']) if has_erase(t) else 0


def clean_erase(e):
    """A saved 'erase' entry checked and converted to plain numbers, or None."""
    try:
        st = [[float(v) for v in x] for x in e.get('strokes', []) if len(x) >= 3 and len(x) % 2 == 1]
        if st and float(e['w']) > 0 and float(e['h']) > 0:
            return {'w': float(e['w']), 'h': float(e['h']), 'strokes': st}
    except Exception:
        pass
    return None


def erase_paths(e, sx=1.0, sy=None):
    """[(diameter, Path2D)] of the strokes, scaled by sx / sy."""
    from java.awt.geom import Path2D
    sy = sx if sy is None else sy
    out = []
    for st in e.get('strokes', []):
        p = Path2D.Double()
        p.moveTo(st[1] * sx, st[2] * sy)
        if len(st) == 3:                       # one click: a dot
            p.lineTo(st[1] * sx + 1e-3, st[2] * sy)
        for k in range(3, len(st) - 1, 2):
            p.lineTo(st[k] * sx, st[k + 1] * sy)
        out.append((st[0] * (sx + sy) / 2.0, p))
    return out


def erase_shape(e, sx=1.0, sy=None):
    """The erased area (java.awt.geom.Area), scaled by sx / sy."""
    from java.awt import BasicStroke
    from java.awt.geom import Area
    a = Area()
    for d, p in erase_paths(e, sx, sy):
        a.add(Area(BasicStroke(max(d, 0.5), BasicStroke.CAP_ROUND,
                               BasicStroke.JOIN_ROUND).createStrokedShape(p)))
    return a


def _content_mask(ips, fill, r):
    """Mask (binned r x r), 255 where any plane differs from the
    background value fill (8-bit / RGB: by more than 2, for JPG noise)."""
    from ij.plugin import Binner
    from ij.process import Blitter
    out = None
    for ip in ips:
        if isinstance(ip, ColorProcessor):
            ip = ip.convertToByte(False)
        tol = 2.0 if ip.getBitDepth() == 8 else 0.0
        hi = Binner().shrink(ip, r, r, Binner.MAX) if r > 1 else ip.duplicate()
        lo = Binner().shrink(ip, r, r, Binner.MIN) if r > 1 else ip.duplicate()
        hi, lo = hi.convertToFloat().duplicate(), lo.convertToFloat().duplicate()
        hi.subtract(fill + tol)                  # > 0: brighter than the background
        lo.multiply(-1.0)
        lo.add(fill - tol)                       # > 0: darker than the background
        hi.copyBits(lo, 0, 0, Blitter.MAX)
        hi.setThreshold(1e-6, 1e30, ImageProcessor.NO_LUT_UPDATE)
        m = hi.createMask()
        if out is None:
            out = m
        else:
            out.copyBits(m, 0, 0, Blitter.MAX)
    return out


def _bbox(mask):
    """(x0, y0, x1, y1) of the non-zero pixels (x1 / y1 exclusive), or None."""
    from ij.plugin import Binner
    w, h = mask.getWidth(), mask.getHeight()
    col = Binner().shrink(mask, 1, h, Binner.MAX)      # w x 1: max of each column
    row = Binner().shrink(mask, w, 1, Binner.MAX)      # 1 x h: max of each row
    xs = [x for x in range(w) if col.get(x, 0) > 0]
    if not xs:
        return None
    ys = [y for y in range(h) if row.get(0, y) > 0]
    return xs[0], ys[0], xs[-1] + 1, ys[-1] + 1


def trim_box(ips, e, fill):
    """Crop after erasing (fork): (x0, y0, x1, y1) in e's own pixels, or
    None (nothing to cut). Content = pixels that are neither the
    background value (step 2's fill outside the outline) nor erased.
    A side moves in only where erasing took content away there, and
    keeps the margin step 2 had on that side."""
    if not e or not e.get('strokes'):
        return None
    W, H = ips[0].getWidth(), ips[0].getHeight()
    r = max(1, int(math.ceil(max(W, H) / 1500.0)))      # work on <= 1500 px
    m0 = _content_mask(ips, fill, r)
    c0 = _bbox(m0)
    if c0 is None:
        return None
    c1 = _bbox(erase_ip(m0.duplicate(), e, 0))
    if c1 is None or c1 == c0:
        return None
    mw, mh = m0.getWidth(), m0.getHeight()
    x0, y0 = max(0, c1[0] - c0[0]), max(0, c1[1] - c0[1])
    x1, y1 = min(mw, c1[2] + mw - c0[2]), min(mh, c1[3] + mh - c0[3])
    X0, Y0 = x0 * r, y0 * r
    X1 = W if x1 >= mw else min(W, x1 * r)
    Y1 = H if y1 >= mh else min(H, y1 * r)
    if (X0, Y0, X1, Y1) == (0, 0, W, H):
        return None
    fx, fy = e['w'] / float(W), e['h'] / float(H)
    return (X0 * fx, Y0 * fy, X1 * fx, Y1 * fy)


def crop_box(ip, box, e):
    """Crop ip (any size, scaled from e's w x h) to box from trim_box."""
    sx, sy = ip.getWidth() / float(e['w']), ip.getHeight() / float(e['h'])
    x0, y0 = int(math.floor(box[0] * sx)), int(math.floor(box[1] * sy))
    x1 = min(ip.getWidth(), int(math.ceil(box[2] * sx)))
    y1 = min(ip.getHeight(), int(math.ceil(box[3] * sy)))
    ip.setRoi(x0, y0, max(1, x1 - x0), max(1, y1 - y0))
    out = ip.crop()
    ip.resetRoi()
    return out


def erase_ip(ip, e, fill):
    """Fill the erased area of ip (any size: scaled from e's w x h)."""
    if not e or not e.get('strokes'):
        return ip
    from ij.gui import ShapeRoi
    roi = ShapeRoi(erase_shape(e, ip.getWidth() / float(e['w']), ip.getHeight() / float(e['h'])))
    if isinstance(ip, ColorProcessor):
        ip.setColor(int(fill))
    else:
        ip.setValue(fill)
    ip.fill(roi)
    return ip


def oriented_px(w, h, rot):
    """Pixel size after rotate_enlarge."""
    a = norm_rot(rot)
    if a in (0.0, 180.0, -180.0):
        return w, h
    if a in (90.0, -90.0):
        return h, w
    r = math.radians(a)
    return (int(math.ceil(abs(w * math.cos(r)) + abs(h * math.sin(r)))),
            int(math.ceil(abs(w * math.sin(r)) + abs(h * math.cos(r)))))


def common_canvas(items, log=None, size_of=None):
    """One box enclosing every (flipped / rotated, moved) image around the
    shared point (top center of each frame, as on screen): (W, H, left, top).
    size_of(item) -> (w, h): sizes already known (default: file headers)."""
    l = t = rr = b = None
    for it in items:
        try:
            w, h = size_of(it) if size_of else image_dims(it.files[0])
        except Exception as e:
            if log: log("[Orienter] size of %s: %s" % (it.label, e))
            continue
        fw, fh = oriented_px(w, h, it.tags.get('rot', 0))
        x0 = int(round(it.tags.get('dx', 0))) - fw // 2
        y0 = int(round(it.tags.get('dy', 0)))
        l = x0 if l is None else min(l, x0)
        t = y0 if t is None else min(t, y0)
        rr = x0 + fw if rr is None else max(rr, x0 + fw)
        b = y0 + fh if b is None else max(b, y0 + fh)
    if l is None:
        return None
    return (rr - l, b - t, l, t)


def tag_text(t):
    parts = []
    if t.get('flip_h'):
        parts.append("F")
    r = norm_rot(t.get('rot', 0))
    if r:
        parts.append(("R%g" % r))
    if t.get('dx') or t.get('dy'):
        parts.append("X%+d Y%+d" % (t.get('dx', 0), t.get('dy', 0)))
    if has_erase(t):
        parts.append("E%d" % erase_count(t))
    if has_center(t):
        parts.append("C")
    return " ".join(parts)


# ==============================================================
# Loading
# ==============================================================

class Item(object):
    def __init__(self, key, label, files, sort_key, sample=""):
        self.key = key            # sec_id (project) or set id (folder)
        self.label = label
        self.files = files        # absolute paths
        self.sort_key = sort_key
        self.sample = sample or "(all)"
        self.tags = dict(IDENTITY)
        self.validated = False
        self.base = None          # export folder this item came from
        # fork: section order. orig_nnn = number in the section's file names
        # (project mode; None in folder mode), nnn = number it is exported
        # under after the arrow buttons moved it (see renumber_sample)
        self.orig_nnn = None
        self.nnn = None
        self._saved_nnn = None

    def reordered(self):
        return self.nnn is not None and self.nnn != self.orig_nnn

    def modified(self):
        return not is_identity(self.tags) or self.reordered()

    def set_saved(self, t):
        self.tags = {'rot': norm_rot(t.get('rot', 0)), 'flip_h': bool(t.get('flip_h')),
                     'dx': float(t.get('dx', 0)), 'dy': float(t.get('dy', 0))}
        e = clean_erase(t['erase']) if t.get('erase') else None
        if e:
            self.tags['erase'] = e
        c = clean_center(t['center']) if t.get('center') else None
        if c:
            self.tags['center'] = c
        self.validated = bool(t.get('validated'))
        self._saved_nnn = t.get('nnn')

    def record(self):
        d = dict(self.tags)
        d['validated'] = self.validated
        if self.reordered():
            d['nnn'] = self.nnn
        return d

    def worth_saving(self):
        return self.modified() or self.validated


def _kind_label(base, path):
    rel = os.path.relpath(path, base).replace('\\', '/')
    d = rel.split('/')[0] if '/' in rel else "."      # the type folder, not the subfolders below it
    stem = os.path.splitext(os.path.basename(rel))[0]
    ch = re.split(r"[_\-\s]+", stem)[-1]
    return "%s/%s" % (d, ch)


def find_project_root(folder):
    """Walk up from an export folder to a project that lists it."""
    d = os.path.abspath(folder)
    for _ in range(8):
        p = os.path.dirname(d) if _ else d
        if os.path.exists(spp.project_path(p)):
            return p
        if p == os.path.dirname(p):
            break
        d = p
    return None


def _load_json(path):
    f = open(path, 'r')
    try:
        return json.load(f)
    finally:
        f.close()


def load_export(root, proj, export_dir):
    f = open(os.path.join(export_dir, "sections.csv"), 'rb')
    try:     # csv gives utf-8 bytes; names may be non-ASCII
        rows = [dict((k, v.decode("utf-8") if isinstance(v, str) else v)
                     for k, v in r.items()) for r in csv.DictReader(f)]
    finally:
        f.close()
    items = []
    for r in rows:
        files = [os.path.join(export_dir, f) for f in (r.get('files') or "").split(';') if f]
        files = [f for f in files if os.path.exists(f)]
        if not files:
            continue
        # NNN_files: number in the file names when a step-3 export renumbered them
        num = r.get('NNN_files') or r['NNN']
        it = Item(r['sec_id'], "%s %s" % (num, r.get('sample', '')),
                  files, (int(num), r['sec_id']), r.get('sample', ''))
        it.base = export_dir
        it.orig_nnn = it.nnn = num
        t = (proj or {}).get('orientation', {}).get(r['sec_id'])
        if t:
            it.set_saved(t)
        items.append(it)
    apply_saved_order(items)
    items.sort(key=lambda i: (int(i.nnn), i.key))
    return items


# --------------------------------------------------------------
# Section order (fork): within a sample the sections keep their set of
# numbers; moving one with the arrow buttons hands the numbers out again
# in the new order, and the export renames the files to match.
# --------------------------------------------------------------

def renumber_sample(items_in_order):
    """Give the sample's numbers (smallest first) to its items in this order."""
    nums = sorted((it.orig_nnn for it in items_in_order if it.orig_nnn is not None), key=int)
    if len(nums) != len(items_in_order):
        return
    for it, n in zip(items_in_order, nums):
        it.nnn = n


def apply_saved_order(items):
    """Saved export numbers (record()['nnn']), per sample, when they are
    still a reordering of that sample's own numbers; otherwise dropped
    (the numbering changed in step 2 since)."""
    by_s = {}
    for it in items:
        by_s.setdefault(it.sample, []).append(it)
    for s, its in by_s.items():
        want = [it._saved_nnn or it.orig_nnn for it in its]
        own = sorted(it.orig_nnn for it in its)
        if any(it._saved_nnn for it in its):
            if None not in want and sorted(want) == own:
                for it, n in zip(its, want):
                    it.nnn = n
            else:
                IJ.log("[Orienter] saved section order of sample %s no longer matches the "
                       "numbering; ignored" % s)


_NUM_RE_CACHE = {}


def renumber_name(name, old, new):
    """name with the section number old replaced by new: old must occur
    exactly once as a whole number. Raises ValueError otherwise."""
    rx = _NUM_RE_CACHE.get(old)
    if rx is None:
        rx = _NUM_RE_CACHE[old] = re.compile(r'(?<!\d)' + re.escape(old) + r'(?!\d)')
    hits = rx.findall(name)
    if len(hits) != 1:
        raise ValueError(u"cannot renumber %s: the number %s appears %d times in the name"
                         % (name, old, len(hits)))
    return rx.sub(new, name)


def is_cropper_export(d):
    """A Section Cropper export not yet re-oriented (an 'oriented in place'
    folder also holds the Cropper md, but its files are already turned)."""
    if not os.path.exists(os.path.join(d, "sections.csv")):
        return False
    try:
        names = os.listdir(d)
        if any(f.startswith("SectionOrienter__") for f in names):
            return False
        return any(f.startswith("SectionCropper__") and f.endswith("_export parameters.md")
                   for f in names)
    except Exception:
        return False


def find_exports(folder, max_depth=3):
    """Section Cropper export folders at or below folder (stage-3
    outputs, which carry a copied sections.csv, are not included)."""
    out = []
    top = os.path.abspath(folder).rstrip("\\/")
    for d, dirs, files in os.walk(top):
        depth = d[len(top):].count(os.sep)
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = sorted(x for x in dirs if not x.startswith('.'))
        if is_cropper_export(d):
            out.append(d)
            dirs[:] = []
    return out


def load_exports(proj, dirs, log=None):
    """All exports as one series. A section present in several exports
    is taken from the newest one (sections.csv modification time)."""
    dirs = sorted(dirs, key=lambda d: os.path.getmtime(os.path.join(d, "sections.csv")))
    by_key = {}
    for d in dirs:
        for it in load_export(None, proj, d):
            if it.key in by_key and log:
                log("[Orienter] %s: using %s (newer than %s)" % (
                    it.label, os.path.basename(d), os.path.basename(by_key[it.key].base)))
            by_key[it.key] = it
    items = list(by_key.values())
    items.sort(key=lambda i: i.sort_key)
    return items


def apply_folder_tags(items, folder):
    tp = os.path.join(folder, TAGS_FILE)
    if os.path.exists(tp):
        saved = _load_json(tp).get('tags', {})
        for it in items:
            if it.key in saved:
                it.set_saved(saved[it.key])


def list_images(folder):
    out = []
    for d, dirs, files in os.walk(folder):
        dirs[:] = sorted(x for x in dirs if not x.startswith('.'))
        for f in sorted(files):
            if os.path.splitext(f)[1].lower() in IMG_EXT:
                out.append(os.path.join(d, f))
    return out


def load_folder(folder):
    files = list_images(folder)
    groups = None
    if files:
        try:
            res = fnp.parse_files(files)
            if res['status'] == 'OK':
                groups = res['sets']
        except Exception:
            groups = None
    items = []
    if groups:
        for sid in sorted(groups):
            fs = [groups[sid][c] for c in sorted(groups[sid])]
            items.append(Item(sid, sid, fs, sid))
    else:
        for f in files:
            k = os.path.relpath(f, folder).replace('\\', '/')
            items.append(Item(k, os.path.basename(f), [f], k))
    tp = os.path.join(folder, TAGS_FILE)
    if os.path.exists(tp):
        saved = _load_json(tp).get('tags', {})
        for it in items:
            t = saved.get(it.key)
            if t:
                it.set_saved(t)
    return items


def samples_in_order(items):
    out = []
    for it in items:
        if it.sample not in out:
            out.append(it.sample)
    return out


def preview_kinds(items, base):
    kinds = {}
    for it in items:
        for f in it.files:
            k = _kind_label(it.base or base, f)
            kinds[k] = kinds.get(k, 0) + 1
    # most complete first, merged-looking first
    return sorted(kinds, key=lambda k: (-kinds[k], 'merge' not in k.lower(), k))


def preview_file(item, base, kind):
    for f in item.files:
        if _kind_label(item.base or base, f) == kind:
            return f
    return item.files[0]


# ==============================================================
# Images
# ==============================================================

def _imageio_reader(path):
    from javax.imageio import ImageIO
    from java.io import File
    iis = ImageIO.createImageInputStream(File(path))
    rs = ImageIO.getImageReaders(iis)
    if not rs.hasNext():
        iis.close()
        return None, None
    rd = rs.next()
    rd.setInput(iis)
    return rd, iis


def image_dims(path):
    """(w, h) from the file header only (~1 ms). Bio-Formats is avoided
    here: for JPEG it decodes the whole image just to report a size."""
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.tif', '.tiff'):
        from ij.io import TiffDecoder
        fi = TiffDecoder(os.path.dirname(path) + os.sep, os.path.basename(path)).getTiffInfo()
        return fi[0].width, fi[0].height
    rd, iis = _imageio_reader(path)
    if rd is not None:
        try:
            return rd.getWidth(0), rd.getHeight(0)
        finally:
            rd.dispose(); iis.close()
    imp = IJ.openImage(path)
    return imp.getWidth(), imp.getHeight()


def load_fast(path, n):
    """Display image (java BufferedImage) reduced by the integer factor n.
    JPEG/PNG: the decoder skips pixels itself (subsampling, ~15x faster
    than open + resize). TIFF: open + n x n average binning; 16/32-bit
    get a per-image auto display range."""
    from ij.plugin import Binner
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.jpg', '.jpeg', '.png'):
        rd, iis = _imageio_reader(path)
        if rd is not None:
            try:
                p = rd.getDefaultReadParam()
                if n > 1:
                    p.setSourceSubsampling(n, n, 0, 0)
                return rd.read(0, p)
            finally:
                rd.dispose(); iis.close()
    imp = IJ.openImage(path)
    if imp is None:
        raise IOError("cannot open " + path)
    ip = imp.getProcessor()
    if n > 1:
        ip = Binner().shrink(ip, n, n, Binner.AVERAGE)
    if not isinstance(ip, ColorProcessor) and ip.getBitDepth() != 8:
        _auto_range(ip)
        ip = ip.convertToByte(True)
    imp.close()
    return ip.getBufferedImage()


def load_scaled(path, k):
    """8-bit gray or RGB processor scaled by k (<= 1). 16/32-bit images
    get a per-image auto display range."""
    imp = IJ.openImage(path)
    if imp is None:
        raise IOError("cannot open " + path)
    ip = imp.getProcessor()
    if not isinstance(ip, ColorProcessor) and ip.getBitDepth() != 8:
        _auto_range(ip)
        ip = ip.convertToByte(True)
    if k < 0.999:
        w, h = ip.getWidth(), ip.getHeight()
        ip.setInterpolationMethod(ImageProcessor.BILINEAR)
        ip = ip.resize(max(1, int(round(w * k))), max(1, int(round(h * k))), True)
    imp.close()
    return ip


def oriented_size(w, h, tags):
    a = math.radians(norm_rot(tags.get('rot', 0)))
    return (abs(w * math.cos(a)) + abs(h * math.sin(a)),
            abs(w * math.sin(a)) + abs(h * math.cos(a)))


def _auto_range(ip, sat=0.0035):
    hist = ip.getHistogram()
    total = sum(hist)
    if total <= 0:
        return
    lo_t, hi_t = total * sat, total * (1 - sat)
    run, lo, hi = 0, 0, len(hist) - 1
    for v in range(len(hist)):
        run += hist[v]
        if run <= lo_t: lo = v
        if run <= hi_t: hi = v
    ip.setMinAndMax(lo, max(lo + 1, hi))


def rotate_enlarge(ip, angle, fill):
    """Rotate clockwise by angle (deg); canvas grows to fit."""
    a = norm_rot(angle)
    if a == 0.0:
        return ip
    if a in (90.0, -90.0, 180.0, -180.0):
        k = int(round(a / 90.0)) % 4
        for _ in range(k):
            ip = ip.rotateRight()
        return ip
    w, h = ip.getWidth(), ip.getHeight()
    r = math.radians(a)
    nw = int(math.ceil(abs(w * math.cos(r)) + abs(h * math.sin(r))))
    nh = int(math.ceil(abs(w * math.sin(r)) + abs(h * math.cos(r))))
    big = ip.createProcessor(nw, nh)
    if isinstance(big, ColorProcessor):
        big.setColor(int(fill)); big.fill()
    else:
        big.setValue(fill); big.fill()
    big.insert(ip, (nw - w) // 2, (nh - h) // 2)
    big.setInterpolationMethod(ImageProcessor.BILINEAR)
    big.setBackgroundValue(fill)
    big.rotate(a)
    return big


def orient_ip(ip, tags, fill, canvas=None, mid=None):
    """Flip, then rotate (own bounding box; padded so that mid, a point
    of ip from mid_point, is on the vertical center line). canvas =
    (W, H, left, top) from common_canvas: placed by its move on that
    shared box instead."""
    pad = center_pad(mid, ip.getWidth(), ip.getHeight(), tags) if canvas is None else 0
    if tags.get('flip_h'):
        ip = ip.duplicate()
        ip.flipHorizontal()
    ip = rotate_enlarge(ip, tags.get('rot', 0), fill)
    if canvas is None:
        if not pad:
            return ip
        out = ip.createProcessor(ip.getWidth() + abs(pad), ip.getHeight())
        if isinstance(out, ColorProcessor):
            out.setColor(int(fill)); out.fill()
        else:
            out.setValue(fill); out.fill()
        out.insert(ip, 0 if pad > 0 else -pad, 0)
        return out
    W, H, l, t = canvas
    out = ip.createProcessor(W, H)
    if isinstance(out, ColorProcessor):
        out.setColor(int(fill)); out.fill()
    else:
        out.setValue(fill); out.fill()
    out.insert(ip, int(round(tags.get('dx', 0))) - ip.getWidth() // 2 - l,
               int(round(tags.get('dy', 0))) - t)
    return out


def preview_ip(ip, size0, tags, k, canvas=None, fill=0, info=None):
    """Export preview (fork): what orient_ip makes of the original, at k
    preview px per original px. ip: any reduced copy of the original,
    size0 = (w, h) of the original; tags / canvas in original px.
    info (dict): gets 'box', the crop after erasing (see trim_box)."""
    w0, h0 = size0
    ip = ip.resize(max(1, int(round(w0 * k))), max(1, int(round(h0 * k))), True)
    e = tags.get('erase')
    box = trim_box([ip], e, fill) if e and canvas is None else None
    mid = mid_point(tags, ip.getWidth(), ip.getHeight(), box, e) if canvas is None else None
    erase_ip(ip, e, fill)
    if box:
        ip = crop_box(ip, box, e)
    if info is not None:
        info['box'] = box
    t = dict(tags)
    t['dx'], t['dy'] = tags.get('dx', 0) * k, tags.get('dy', 0) * k
    if canvas is not None:
        W, H, l, tp = canvas
        canvas = (max(1, int(round(W * k))), max(1, int(round(H * k))),
                  int(round(l * k)), int(round(tp * k)))
    return orient_ip(ip, t, fill, canvas, mid)


def _open(src):
    """ImagePlus of src; an OME-TIFF through Bio-Formats (full resolution,
    channels as a hyperstack, pixel size kept)."""
    if omp.is_ome(src):
        from loci.plugins import BF
        imps = BF.openImagePlus(src)
        if not imps:
            return None
        imp = imps[0]
        # Bio-Formats labels planes 'c:1/3 - file': put the channel names back
        names = omp.channel_names(src)
        st = imp.getStack()
        if imp.getNSlices() * imp.getNFrames() == 1 and len(names) == st.getSize():
            for i, n in enumerate(names):
                if n:
                    st.setSliceLabel(n, i + 1)
        return imp
    return IJ.openImage(src)


def apply_file(src, dst, tags, fill_raw, canvas=None, um=None, trim=None):
    """Orient src into dst. um: pixel size (um) to write when src carries
    none. dst '*.ome.tif': pyramidal OME-TIFF (OmePyramid).
    trim: a dict shared by the files of one section: erased sections
    (own box, canvas None) are cropped to what is left (trim_box),
    with one box, found on the first file, for all of its files."""
    imp = _open(src)
    if imp is None:
        raise IOError("cannot open " + src)
    fill = 0 if imp.getBitDepth() in (8, 24) else fill_raw
    stack = imp.getStack()
    out = None
    er = tags.get('erase') if has_erase(tags) else None
    box = None
    if er and canvas is None:
        if trim is None:
            trim = {}
        if 'box' not in trim:
            trim['box'] = trim_box([stack.getProcessor(i) for i in range(1, stack.getSize() + 1)],
                                   er, fill)
        box = trim['box']
    mid = mid_point(tags, imp.getWidth(), imp.getHeight(), box, er) if canvas is None else None
    for i in range(1, stack.getSize() + 1):
        ip = stack.getProcessor(i)
        if er:                                   # erased areas, before orienting
            ip = erase_ip(ip.duplicate(), er, fill)
            if box:                              # then the crop shrinks to what is left
                ip = crop_box(ip, box, er)
        ip = orient_ip(ip, tags, fill, canvas, mid)
        if out is None:
            out = ImageStack(ip.getWidth(), ip.getHeight(), stack.getColorModel())
        out.addSlice(stack.getSliceLabel(i), ip)
    res = ImagePlus(imp.getTitle(), out)
    res.setCalibration(imp.getCalibration())
    if imp.isComposite() or imp.getNChannels() > 1:
        res.setDimensions(imp.getNChannels(), imp.getNSlices(), imp.getNFrames())
    if imp.isComposite():
        # keep channel LUTs and per-channel display ranges (merged_orig_color)
        comp = CompositeImage(res, imp.getMode())
        for c in range(1, imp.getNChannels() + 1):
            imp.setPositionWithoutUpdate(c, 1, 1)
            comp.setPositionWithoutUpdate(c, 1, 1)
            comp.setChannelLut(imp.getChannelLut(c))
            comp.setDisplayRange(imp.getDisplayRangeMin(), imp.getDisplayRangeMax())
        comp.setPositionWithoutUpdate(1, 1, 1)
        res = comp
    elif imp.getBitDepth() not in (8, 24):
        res.setDisplayRange(imp.getDisplayRangeMin(), imp.getDisplayRangeMax())
    if um and omp.um_per_px(res) is None:      # step-2 file without a pixel size
        omp.set_um_per_px(res, um)
    ensure_dir(os.path.dirname(dst))
    if omp.is_ome(dst):
        omp.write_pyramid(res, dst)
        imp.close()
        return
    ext = os.path.splitext(dst)[1].lower()
    fs = FileSaver(res)
    if ext in ('.jpg', '.jpeg'):
        FileSaver.setJpegQuality(95)
        ok = fs.saveAsJpeg(dst)
    elif ext == '.png':
        ok = fs.saveAsPng(dst)
    else:
        ok = fs.saveAsTiff(dst)
    imp.close()
    if not ok:
        raise IOError("could not write " + dst)


# ==============================================================
# Save / apply
# ==============================================================

def save_tags_folder(folder, items):
    data = {'tags': dict((it.key, it.record()) for it in items if it.worth_saving()),
            'saved': time.strftime("%Y-%m-%dT%H:%M:%S")}
    f = open(os.path.join(folder, TAGS_FILE), 'w')
    try:
        json.dump(data, f, indent=1, sort_keys=True)
    finally:
        f.close()


def save_tags_project(root, items):
    def fn(p):
        o = p.setdefault('orientation', {})
        for it in items:
            if it.worth_saving():
                o[it.key] = it.record()
            else:
                o.pop(it.key, None)
    return spp.update_project(root, fn)


ORIENTED_PREFIX = "oriented_"


def oriented_dir(folder):
    """'<parent>/oriented_<name>' beside a section folder."""
    f = os.path.abspath(folder).rstrip("\\/")
    return os.path.join(os.path.dirname(f), ORIENTED_PREFIX + os.path.basename(f))


def item_groups(items, base):
    """{section folder: [items]} (several Cropper exports may be merged)."""
    g = {}
    for it in items:
        g.setdefault(os.path.abspath(it.base or base), []).append(it)
    return g


def _tif_twin(f, b):
    """The TIF of the same output beside a JPG ('<kind>_JPG/<sub>/x.jpg' ->
    '<kind>_TIF/<sub>/x.tif', b = section folder), or None: JPGs are
    re-oriented from it, so they are compressed only once."""
    parts = os.path.relpath(f, b).replace('\\', '/').split('/')
    if len(parts) < 2 or not parts[0].upper().endswith("_JPG"):
        return None
    parts[0] = parts[0][:-4] + "_TIF"
    stem = os.path.splitext(parts[-1])[0]
    for ext in ('.tif', '.tiff'):
        t = os.path.join(b, *(parts[:-1] + [stem + ext]))
        if os.path.exists(t):
            return t
    return None


def _is_tif(f):
    return os.path.splitext(f)[1].lower() in ('.tif', '.tiff')


_tif_um = omp.tif_um


def plan_apply(items, base, new_folder, common=False, pyramid=False, um_for=None):
    """new_folder True: every file into 'oriented_<section folder>' beside
    it (re-oriented or copied; the section files stay). False: the section
    folder itself is renamed to 'oriented_<name>' (see rename_for_apply)
    and only the re-oriented files are rewritten there.
    common: every image on one shared box (keeps the moves), else each
    image flipped / rotated in its own bounding box (moves ignored).
    pyramid (new folder only): TIF files are written as pyramidal
    '.ome.tif' (OmePyramid); JPG / PNG as before.
    um_for(item): pixel size (um) to write into files that carry none.
    Moved sections (item.reordered()) are written under their new number;
    that needs new_folder (ValueError otherwise, or when a file name does
    not hold its number exactly once)."""
    if not new_folder and any(it.reordered() for it in items):
        raise ValueError("Sections were moved: their files are renamed, which needs "
                         "'Write all files to a new folder'")
    canvas = common_canvas(items) if common else None
    pyramid = pyramid and new_folder
    jobs = []
    for b, its in sorted(item_groups(items, base).items()):
        out = oriented_dir(b)
        for it in its:
            ident = canvas is None and not turns(it.tags)
            if ident and not new_folder:
                continue
            um = um_for(it) if um_for else None
            for f in it.files:
                rel = os.path.relpath(f, b)
                read = f
                twin = None if ident else _tif_twin(f, b)
                if twin:
                    read = twin
                if not new_folder:      # read after the folder rename
                    read = os.path.join(out, os.path.relpath(read, b))
                if it.reordered():          # new number in the name
                    rel = os.path.join(os.path.dirname(rel),
                                       renumber_name(os.path.basename(rel), it.orig_nnn, it.nnn))
                to_ome = pyramid and _is_tif(f)
                if to_ome:
                    rel = omp.ome_name(rel)
                dst = os.path.join(out, rel)
                if not ident:
                    action = "transform (from TIF)" if twin else "transform"
                elif to_ome:
                    action = "OME pyramid"
                elif um and _is_tif(f) and not omp.is_ome(f) and _tif_um(f) is None:
                    action = "copy + pixel size"     # re-saved, not copied
                else:
                    action = "copy"
                jobs.append({'label': it.label, 'key': it.key, 'src': f, 'read': read,
                             'dst': dst, 'group': b, 'out': out,
                             'file': (os.path.basename(out) + "/" + rel).replace('\\', '/'),
                             'action': action,
                             'tags': (tag_text(it.tags) or "-") + (
                                 u"  #%s -> #%s" % (it.orig_nnn, it.nnn) if it.reordered() else u""),
                             'status': ("in place" if not new_folder else
                                        "exists (overwrite)" if os.path.exists(dst) else "ok"),
                             '_tags': dict(it.tags), '_canvas': canvas, '_um': um})
    # in place, a JPG is re-oriented from its TIF before that TIF is rewritten
    jobs.sort(key=lambda j: 0 if j['read'] != j['dst'] else 1)
    return jobs


def rename_for_apply(items, base):
    """In-place mode: rename every section folder to 'oriented_<name>'
    first, so a half-done run is never mistaken for plain section files."""
    for b in sorted(item_groups(items, base)):
        os.rename(b, oriented_dir(b))


def _job_bytes(j):
    try:
        return os.path.getsize(j['read'] if os.path.exists(j['read']) else j['src'])
    except OSError:
        return 0


# ---- parallel export (fork) -----------------------------------------
# Each file is opened, erased / cropped, turned and written (pyramid:
# downsampled and compressed tile by tile) on one thread, so one export
# file used one core. run_apply hands whole sections to several workers
# at once: the files of a section stay together, in plan order (one crop
# box after erasing; in place, a JPG reads its TIF before that TIF is
# rewritten). The number of workers follows the cores and free memory.

MAX_WORKERS = 8
PEAK_FACTOR = 6        # memory of one file in work / its pixel bytes


def _job_pixel_bytes(j):
    """Rough size of a job's image in memory (bytes)."""
    path = j['read'] if os.path.exists(j['read']) else j['src']
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    try:
        w, h = image_dims(path)
    except Exception:
        return size * 4
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.jpg', '.jpeg', '.png'):
        return w * h * 4
    if omp.is_ome(path):                  # compressed: several bytes per stored byte
        return max(size * 4, w * h)
    return max(size, w * h)


def auto_workers_cap():
    """The automatic limit before memory: cores minus two, at most MAX_WORKERS."""
    from java.lang import Runtime
    return min(MAX_WORKERS, max(1, Runtime.getRuntime().availableProcessors() - 2))


def apply_workers(jobs, log=None, want=None):
    """How many sections to export at once: cores (leaving two for the
    rest of the machine), MAX_WORKERS, and the free Java memory against
    the largest image's peak. want: the number chosen in the export
    dialog (replaces the cores / MAX_WORKERS limit; memory still applies)."""
    from java.lang import Runtime
    rt = Runtime.getRuntime()
    cores = rt.availableProcessors()
    free = rt.maxMemory() - (rt.totalMemory() - rt.freeMemory())
    work = [j for j in jobs if j['action'] != 'copy']
    peak = max([_job_pixel_bytes(j) for j in work] or [0]) * PEAK_FACTOR
    n_sec = len(set((j['group'], j['key']) for j in jobs))
    n = min(want if want else auto_workers_cap(), max(1, n_sec))
    if peak > 0:
        n = min(n, max(1, int(free * 0.75 // peak)))
    if log:
        log("[Orienter] export: %d section(s) at once (%s; %d cores, %.1f GB free, "
            "largest image ~%.2f GB in work)" % (n, ("set to %d in the export dialog" % want)
                                                 if want else "automatic", cores, free / 1e9,
                                                 peak / 1e9))
    return n


def ensure_dir(d):
    """makedirs that tolerates another export thread creating d at the same time."""
    try:
        os.makedirs(d)
    except OSError:
        if not os.path.isdir(d):
            raise


def _run_job(j, fill_raw, trims):
    if j['action'] == "copy":
        ensure_dir(os.path.dirname(j['dst']))
        shutil.copy2(j['read'], j['dst'])
    else:
        apply_file(j['read'], j['dst'], j['_tags'], fill_raw, j.get('_canvas'),
                   j.get('_um'), trims.setdefault(j['key'], {}))


def run_apply(jobs, fill_raw, prog, workers=None, log=None, want=None):
    """Write every job; sections run in parallel (workers: how many at
    once, default apply_workers(jobs, log, want)). A section that runs out of memory is
    done again alone at the end. Returns (files done, errors)."""
    import threading
    from java.lang import OutOfMemoryError, System, Throwable
    sections, order = {}, []
    for j in jobs:
        k = (j['group'], j['key'])
        if k not in sections:
            sections[k] = []
            order.append(k)
        sections[k].append(j)
    if workers is None:
        workers = apply_workers(jobs, log, want)
    workers = max(1, min(workers, len(order) or 1))
    eta = getattr(prog, 'eta', None)
    if eta:                               # in place the folder is renamed already
        sizes = dict((id(j), _job_bytes(j)) for j in jobs)
        eta.set_total(sum(sizes.values()))
    lock = threading.Lock()
    state = {'next': 0, 'done': 0, 'started': 0}
    errors, retry = [], []
    trims = {}                            # section key -> crop after erasing
    busy = {}                             # thread name -> file in work

    def show(j):
        with lock:
            state['started'] += 1
            busy[threading.current_thread().getName()] = j
            n_busy = len(busy)
            k = state['done']
        prog.update(k, "%s  %s%s" % (j['label'], j['file'],
                                     ("   (%d at once)" % n_busy) if n_busy > 1 else ""))

    def run_section(sec, jl):
        for j in jl:
            if prog.cancelled:
                return
            show(j)
            try:
                _run_job(j, fill_raw, trims)
                j['done'] = True
                with lock:
                    state['done'] += 1
            except OutOfMemoryError:
                raise
            except (Exception, Throwable) as e:   # Java errors too, or a worker dies silently
                with lock:
                    errors.append("%s: %s" % (j['file'], e))
            finally:
                with lock:
                    busy.pop(threading.current_thread().getName(), None)
            if eta:
                eta.add(sizes[id(j)])

    def worker():
        while not prog.cancelled:
            with lock:
                if state['next'] >= len(order):
                    return
                sec = order[state['next']]
                state['next'] += 1
            jl = [j for j in sections[sec] if not j.get('done')]
            try:
                run_section(sec, jl)
            except OutOfMemoryError:
                with lock:
                    busy.pop(threading.current_thread().getName(), None)
                    retry.append(sec)

    if workers == 1:
        worker()
    else:
        ts = [threading.Thread(target=worker, name="orienter-export-%d" % i)
              for i in range(workers)]
        for t in ts:
            t.setDaemon(True)
            t.start()
        for t in ts:
            t.join()
    for sec in retry:                     # out of memory in parallel: alone now
        if prog.cancelled:
            break
        System.gc()
        if log:
            log("[Orienter] export: %s again on its own (out of memory)" % sec[1])
        try:
            run_section(sec, [j for j in sections[sec] if not j.get('done')])
        except OutOfMemoryError:
            errors.append("%s: out of memory" % sections[sec][0]['label'])
    if not prog.cancelled:
        errors.extend(check_written(jobs, errors))
    return len([j for j in jobs if j.get('done')]), errors


def check_written(jobs, errors):
    """Quick check after an export: every file is there, not empty, and its
    header gives a size. Returns error lines for files missing or broken
    that no error reported yet."""
    out = []
    for j in jobs:
        if any(e.startswith(j['file'] + ":") for e in errors):
            continue
        try:
            if not os.path.isfile(j['dst']):
                raise IOError("not written")
            if os.path.getsize(j['dst']) == 0:
                raise IOError("empty file")
            w, h = image_dims(j['dst'])
            if w <= 0 or h <= 0:
                raise IOError("no image size in the header")
        except (Exception, Throwable) as e:
            j['done'] = False
            out.append("%s: check failed: %s" % (j['file'], e))
    return out


def write_apply_records(out_dir, items, jobs, done, errors, stamp, source, cancelled, in_place=False):
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    f = open(os.path.join(out_dir, "orientation.csv"), 'wb')
    try:
        w = csv.writer(f)
        w.writerow(['key', 'label', 'sample', 'validated', 'flip_h', 'rot', 'dx', 'dy', 'files',
                    'NNN', 'NNN_export', 'erase_strokes', 'center_xy'])
        for it in items:
            w.writerow([unicode(v if v is not None else "").encode("utf-8") for v in (
                it.key, it.label, it.sample, it.validated,
                it.tags.get("flip_h"), it.tags.get("rot"), it.tags.get("dx", 0), it.tags.get("dy", 0),
                ";".join(os.path.basename(x) for x in it.files), it.orig_nnn, it.nnn,
                erase_count(it.tags),
                ("%.1f %.1f" % (it.tags['center']['x'], it.tags['center']['y']))
                if has_center(it.tags) else "")])
    finally:
        f.close()
    # carry each section map forward (mirrored) so the output is a valid
    # stage-3 input again; files renamed on the way (x.tif -> x.ome.tif)
    # are listed under their new names
    ren = {}
    for j in jobs:
        a = os.path.relpath(j['src'], j['group']).replace('\\', '/')
        z = os.path.relpath(j['dst'], j['out']).replace('\\', '/')
        if a != z:
            ren[a] = z
    # number now in the file names, per section (moved sections); NNN itself
    # stays the project's number, so step 2 does not call the folder stale
    num = dict((it.key, it.nnn) for it in items if it.nnn is not None)
    for b in sorted(set(it.base or source for it in items)):
        sc = os.path.join(b, "sections.csv")
        d = os.path.join(out_dir, os.path.relpath(b, source))
        dst = os.path.join(d, "sections.csv")
        if os.path.exists(sc) and os.path.abspath(sc) != os.path.abspath(dst):
            if not os.path.isdir(d):
                os.makedirs(d)
            if not ren and not any(it.reordered() for it in items):
                shutil.copy2(sc, dst)
                continue
            fi = open(sc, 'rb')
            try:
                rows = list(csv.reader(fi))
            finally:
                fi.close()
            head = rows[0] if rows else []
            if 'NNN_files' not in head:
                head.append('NNN_files')
                for r in rows[1:]:
                    r.append("")
            k = head.index('files') if 'files' in head else -1
            kn, ks, kf = (head.index(c) if c in head else -1 for c in ('NNN', 'sec_id', 'NNN_files'))
            for r in rows[1:]:
                if 0 <= k < len(r):
                    r[k] = ";".join(ren.get(f, f) for f in r[k].split(";") if f)
                sid = r[ks].decode("utf-8") if 0 <= ks < len(r) else None
                n = num.get(sid)
                if n is not None and 0 <= kn < len(r) and 0 <= kf < len(r):
                    r[kf] = n.encode("utf-8") if n != r[kn].decode("utf-8") else ""
            fo = open(dst, 'wb')
            try:
                csv.writer(fo).writerows(rows)
            finally:
                fo.close()
    md = codecs.open(os.path.join(out_dir, "SectionOrienter__%s_export parameters.md" % stamp),
                     'w', 'utf-8')
    try:
        n_t = sum(1 for it in items if not is_identity(it.tags))
        md.write("# Section Orienter\n\n- **Slide Image Processor**: %s\n" % spp.VERSION)
        md.write("- **Timestamp**: %s\n- **Source**: `%s`\n"
                 "- **Output**: `%s`\n- **Sections**: %d (%d re-oriented)\n"
                 "- **Files written**: %d%s\n" % (stamp, source, out_dir, len(items),
                                                 n_t, done, " (CANCELLED)" if cancelled else ""))
        md.write("- **Mode**: %s\n" % ("section folder renamed, re-oriented files rewritten in place"
                                       if in_place else "new folder, all files written"))
        md.write("- JPG files are re-oriented from their TIF twin when one exists.\n")
        if any(omp.is_ome(j['dst']) for j in jobs):
            md.write("- **TIF format**: pyramidal OME-TIFF (.ome.tif): resolution levels in "
                     "SubIFDs, 2x downsampling per level, %d x %d tiles, %s (lossless) "
                     "compression\n" % (omp.TILE, omp.TILE, omp.COMPRESSION))
        ums = sorted(set(j['_um'] for j in jobs if j.get('_um')))
        if ums:
            md.write(u"- **Pixel size written where a file had none**: %s %s\n"
                     % (", ".join("%g" % u for u in ums), omp.UM))
        md.write("\nConvention: flip horizontally first, then rotate clockwise.\n")
        if any(has_erase(it.tags) for it in items):
            md.write("Eraser (E<n> = n brush strokes): the erased areas are filled with the "
                     "fill value (0 for 8-bit / RGB) before flipping and rotating. Each image in "
                     "its own box: the image is then cropped to what is left (the sides where "
                     "erasing took content away move in, keeping step 2's margin; one box for "
                     "all files of a section).\n")
        if any(has_center(it.tags) for it in items):
            md.write("Snap center (C): a 'Vertical orient' snap set the line through its two "
                     "points as the vertical center line. Each image in its own box: the image "
                     "is padded with the fill value on one side so that the middle of the two "
                     "points is on the center line (center_xy in orientation.csv, in the "
                     "section image's pixels before flipping).\n")
        moved = [it for it in items if it.reordered()]
        if moved:
            md.write("\n## Moved sections (file number changed)\n\n")
            for it in moved:
                md.write(u"- %s (`%s`): %s -> %s\n" % (it.label, it.key, it.orig_nnn, it.nnn))
        md.write("\n## Re-oriented sections\n\n")
        for it in items:
            if not is_identity(it.tags):
                md.write("- %s (`%s`): %s\n" % (it.label, it.key, tag_text(it.tags)))
        if errors:
            md.write("\n## Errors\n\n")
            for e in errors:
                md.write("- %s\n" % e)
    finally:
        md.close()
