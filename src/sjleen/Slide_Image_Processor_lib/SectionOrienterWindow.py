# ============================================================
# SectionOrienterWindow.py  (stage 3: Section Orienter)
#
#   +--------------------------------------------------------+
#   | Validated | one cell per section of the current sample |
#   | Modified  | (filled = yes, current cell outlined)      |
#   | info: name, i / n in sample, overall, tags             |
#   |                                                        |
#   |            current image, as large as possible,        |
#   |            shown with its flip / rotation applied      |
#   |                                                        |
#   | tools: sample, preview, rotate, keys, save, apply      |
#   +--------------------------------------------------------+
#
# Default keys (editable with "Keys...", stored in Fiji prefs):
#   Left / Right = previous / next image, Up = toggle validated,
#   Down = flip left-right, R / Shift+R = rotate 90 CW / CCW,
#   Q / E = rotate 1 degree CCW / CW, W A S D = move up / left / down /
#   right by 0.2% of the image size (with Shift 1%), Ctrl+Z = undo, Ctrl+S = save (Cmd on a Mac)
#   Esc = cancel the snap tool's first point (again: snap tool off)
# Click a cell = go there, Shift+click = select a range (actions then
# apply to the whole range).
# ============================================================

import os, math, time, threading, traceback
from jarray import zeros

from java.awt       import (Cursor, BorderLayout, FlowLayout, GridLayout, Dimension,
                            Color, Font, BasicStroke, RenderingHints,
                            AlphaComposite, Insets, Rectangle)
from java.awt.event import (ActionListener, MouseAdapter, WindowAdapter,
                            KeyEvent, KeyAdapter, ComponentAdapter, InputEvent)
from java.awt.geom  import AffineTransform, Rectangle2D, Line2D, Ellipse2D
from java.awt.image import BufferedImage, LookupOp, ByteLookupTable
from java.lang      import Runnable, Runtime, System
from javax.swing.event import ChangeListener
from javax.swing    import (JFrame, JPanel, JLabel, JButton, JCheckBox,
                            JComboBox, JTextField, JScrollPane, JOptionPane,
                            JDialog, JTable, JFileChooser, BorderFactory,
                            KeyStroke, AbstractAction, JComponent,
                            SwingUtilities, ListSelectionModel, Box, JSlider,
                            SwingConstants, Timer, BoxLayout, JToggleButton)
from javax.swing.plaf.basic import BasicArrowButton

from ij import IJ, Prefs

import SectionPipelineProject as spp
import SectionOrienterCore as oc
import SectionCropperExport as cex      # ProgressDialog, write_csv, _ROModel


BG       = Color(28, 28, 28)
C_EMPTY  = Color(62, 62, 62)
C_VALID  = Color(60, 175, 95)
C_MOD    = Color(235, 145, 40)
C_CUR    = Color(255, 255, 255)
C_SELR   = Color(90, 150, 255)
SAMPLE_PX   = 3000     # in-memory width of a sample's enclosing box
MEM_CAP_FRAC = 0.75    # heap use above this: stop preloading every sample
LOAD_THREADS = 4       # images decoded in parallel (~0.4 s per big JPG each)

ACTIONS = [  # id, label, default key
    ('prev',     "Previous image",     "LEFT"),
    ('next',     "Next image",         "RIGHT"),
    ('prev_sample', "Previous sample",  "PAGE_UP"),
    ('next_sample', "Next sample",      "PAGE_DOWN"),
    ('validate', "Toggle validated",   "UP"),
    ('flip',     "Flip left-right",    "DOWN"),
    ('rot_cw',   "Rotate 90 CW",       "R"),
    ('rot_ccw',  "Rotate 90 CCW",      "shift R"),
    ('ang_ccw',  "Rotate 1 degree CCW", "Q"),
    ('ang_cw',   "Rotate 1 degree CW",  "E"),
    ('mv_up',    "Move up (Shift: x5)",    "W"),
    ('mv_left',  "Move left (Shift: x5)",  "A"),
    ('mv_down',  "Move down (Shift: x5)",  "S"),
    ('mv_right', "Move right (Shift: x5)", "D"),
    ('undo',     "Undo",               spp.MENU + " Z"),
    ('save',     "Save",               spp.MENU + " S"),
]
PREF = "section_orienter.key."
OLD_DEFAULTS = {'ang_ccw': "A", 'ang_cw': "S"}   # older defaults, now the move keys
MOVES = {'mv_up': (0, -1), 'mv_left': (-1, 0), 'mv_down': (0, 1), 'mv_right': (1, 0)}
C_GRID = Color(85, 85, 85)
C_AXIS = Color(0, 190, 255)
GRID_PX = 40       # grid spacing on screen
PREF_GUIDE = "section_orienter.guide_px"  # horizontal line, image px below the frame top
# snap point selection (fork): turn the image from points clicked on it
SNAP_MODES = ["Off", "Vertical orient", "Horizontal orient", "Select top placement"]
SNAP_V, SNAP_H, SNAP_TOP = 1, 2, 3
C_SNAP = Color(255, 214, 60)
PV_MODES = ["Each image in its own box", "Same size for all images"]
# eraser (fork): brush diameters in screen px (converted to image px per stroke)
ERASER_SIZES = [5, 10, 20, 40, 80, 160]
PREF_ERASER = "section_orienter.eraser_px"
C_ERASED = Color(0, 0, 0)          # erased areas export as the fill value (0)
# parallel export (fork): sections written at once; 0 = automatic
PREF_WORKERS = "section_orienter.export_workers"
WORKERS_SLOWER = (
    u"<html><b>Fewer at once is slower</b> on a fast internal drive (SSD): the export then "
    u"leaves cores unused.<br>It helps when:<br>"
    u"&nbsp;- the export goes to a <b>network share or a USB hard drive</b>: the drive, not "
    u"the processor, is the limit there,<br>&nbsp;&nbsp;and many files written at once can be "
    u"no faster, or even slower, than one at a time;<br>"
    u"&nbsp;- Fiji is short of memory (Edit &gt; Options &gt; Memory &amp; Threads) for very "
    u"large images;<br>"
    u"&nbsp;- you want to keep the computer free for other work while it runs.</html>")
WORKERS_MORE = (
    u"<html><b>More than the automatic number</b> uses every core: the computer may be slow "
    u"to respond during the export.<br>Memory is still checked: fewer run at once when Fiji "
    u"is short of it.</html>")


def parse_ks(s):
    """"R" / "shift R" -> KeyStroke for the key PRESS (a bare letter would
    otherwise parse as a typed character and miss the unshifted key)."""
    if not s:
        return None
    parts = s.split()
    if not any(p in ("pressed", "released", "typed") for p in parts):
        parts.insert(len(parts) - 1, "pressed")
    return KeyStroke.getKeyStroke(" ".join(parts))


def key_text(ks_str):
    ks = parse_ks(ks_str)
    if ks is None:
        return "-"
    mods = KeyEvent.getModifiersExText(ks.getModifiers())
    k = KeyEvent.getKeyText(ks.getKeyCode())
    return (mods + "+" + k) if mods else k


def ks_string(ks):
    s = ks.toString().replace("pressed ", "")
    return s


class _Act(ActionListener):
    def __init__(self, fn): self.fn = fn
    def actionPerformed(self, e):
        try: self.fn()
        except Exception as ex:
            IJ.log("[Orienter] %s" % ex); IJ.log(traceback.format_exc())


class _KeyAct(AbstractAction):
    def __init__(self, fn):
        AbstractAction.__init__(self); self.fn = fn
    def actionPerformed(self, e):
        try: self.fn()
        except Exception as ex:
            IJ.log("[Orienter] %s" % ex); IJ.log(traceback.format_exc())


class _Run(Runnable):
    def __init__(self, fn): self.fn = fn
    def run(self):
        try: self.fn()
        except Exception as ex:
            IJ.log("[Orienter] %s" % ex); IJ.log(traceback.format_exc())


def on_edt(fn):
    SwingUtilities.invokeLater(_Run(fn))


def _btn(text, fn, tip=None):
    b = JButton(text)
    b.setMargin(Insets(2, 7, 2, 7))
    b.setFocusable(False)
    if tip: b.setToolTipText(tip)
    b.addActionListener(_Act(fn))
    return b


def _group(title, comps):
    """Titled box around a row of controls."""
    p = JPanel(FlowLayout(FlowLayout.LEFT, 3, 0))
    b = BorderFactory.createTitledBorder(title)
    b.setTitleFont(Font("SansSerif", Font.PLAIN, 11))
    p.setBorder(b)
    for c in comps:
        p.add(c)
    return p


def _draw_erased(g2, at, bi, tags):
    """Erased areas over the image drawn with transform at (bi px)."""
    e = tags.get('erase')
    if not e or not e.get('strokes'):
        return
    g3 = g2.create()
    g3.transform(at)
    g3.scale(bi.getWidth() / float(e['w']), bi.getHeight() / float(e['h']))
    g3.setColor(C_ERASED)
    for d, path in oc.erase_paths(e):
        g3.setStroke(BasicStroke(max(d, 0.5), BasicStroke.CAP_ROUND, BasicStroke.JOIN_ROUND))
        g3.draw(path)
    g3.dispose()


def draw_oriented(g2, bi, tags, x, y, w, h, alpha=1.0):
    """Fit bi into the box, flip first then rotate clockwise."""
    iw, ih = bi.getWidth(), bi.getHeight()
    a = math.radians(oc.norm_rot(tags.get('rot', 0)))
    rw = abs(iw * math.cos(a)) + abs(ih * math.sin(a))
    rh = abs(iw * math.sin(a)) + abs(ih * math.cos(a))
    s = min(float(w) / rw, float(h) / rh)
    at = AffineTransform()
    at.translate(x + w / 2.0, y + h / 2.0)
    at.rotate(a)
    at.scale(-s if tags.get('flip_h') else s, s)
    at.translate(-iw / 2.0, -ih / 2.0)
    g2 = g2.create()
    if alpha < 1.0:
        g2.setComposite(AlphaComposite.getInstance(AlphaComposite.SRC_OVER, alpha))
    g2.drawImage(bi, at, None)
    _draw_erased(g2, at, bi, tags)
    g2.dispose()


class InfoLabel(JLabel):
    """The info line: always two text lines high. (Fork: a long file name
    wraps the HTML text onto a second line, and Swing first lays a new text
    out on one line, then re-wraps it; the image area below changed height
    twice on every update, so each W A S D step drew the image at another
    size for an instant: the flash seen on Macs, whose wider fonts make the
    line wrap.)"""
    def getPreferredSize(self):
        d = JLabel.getPreferredSize(self)
        i = self.getInsets()
        return Dimension(d.width, 2 * self.getFontMetrics(self.getFont()).getHeight() + i.top + i.bottom)


# ==============================================================
# Status strip: one cell per section of the current sample
# ==============================================================

class Strip(JPanel):
    LABEL_W, ROW_H, GAP, NUM_H = 78, 22, 3, 13

    def __init__(self, win):
        JPanel.__init__(self)
        self.win = win
        self.setBackground(BG)
        self.setPreferredSize(Dimension(100, 2 * self.ROW_H + self.GAP + self.NUM_H + 12))
        strip = self
        class M(MouseAdapter):
            def mousePressed(_s, e):
                i = strip.cell_at(e.getX())
                if i is not None:
                    strip.win.click_cell(i, e.isShiftDown())
        self.addMouseListener(M())

    def _geom(self):
        idx = self.win.sample_idx()
        n = max(1, len(idx))
        x0 = self.LABEL_W
        cw = float(self.getWidth() - x0 - 8) / n
        return idx, x0, cw

    def cell_at(self, x):
        idx, x0, cw = self._geom()
        if x < x0 or cw <= 0:
            return None
        k = int((x - x0) / cw)
        return idx[k] if 0 <= k < len(idx) else None

    def paintComponent(self, g):
        super(Strip, self).paintComponent(g)
        g2 = g.create()
        g2.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        win = self.win
        idx, x0, cw = self._geom()
        y1 = 6
        y2 = y1 + self.ROW_H + self.GAP
        g2.setFont(Font("SansSerif", Font.BOLD, 12))
        g2.setColor(Color(200, 200, 200))
        g2.drawString("Validated", 8, y1 + 16)
        g2.drawString("Modified", 8, y2 + 16)
        sel = win.selection_range()
        small = Font("SansSerif", Font.PLAIN, 10)
        for k, i in enumerate(idx):
            it = win.items[i]
            x = int(x0 + k * cw)
            w = max(1, int(x0 + (k + 1) * cw) - x - (1 if cw >= 4 else 0))
            g2.setColor(C_VALID if it.validated else C_EMPTY)
            g2.fillRect(x, y1, w, self.ROW_H)
            g2.setColor(C_MOD if it.modified() else C_EMPTY)
            g2.fillRect(x, y2, w, self.ROW_H)
            if sel and i in sel:
                g2.setColor(C_SELR)
                g2.fillRect(x, y2 + self.ROW_H + 2, w, 3)
            if cw >= 18:
                g2.setFont(small)
                g2.setColor(Color(150, 150, 150))
                g2.drawString(str(k + 1), x + 2, y2 + self.ROW_H + 13)
        if win.cur in idx:
            k = idx.index(win.cur)
            x = int(x0 + k * cw)
            w = max(3, int(x0 + (k + 1) * cw) - x)
            g2.setColor(C_CUR)
            g2.setStroke(BasicStroke(2.5))
            g2.drawRect(x - 1, y1 - 2, w + 1, 2 * self.ROW_H + self.GAP + 3)
        g2.dispose()


# ==============================================================
# Main image: one zoom for the whole sample (the box enclosing every
# image of the sample fits the view), each image top-center aligned
# ==============================================================

def draw_top_center(g2, bi, tags, s, view_w, top, alpha=1.0, ox=0.0, oy=0.0):
    """ox / oy: the dx / dy shift in screen px (from the frame center)."""
    iw, ih = bi.getWidth(), bi.getHeight()
    rw, rh = oc.oriented_size(iw, ih, tags)
    g2 = g2.create()
    at = AffineTransform()
    at.translate(view_w / 2.0 + ox, top + rh * s / 2.0 + oy)
    at.rotate(math.radians(oc.norm_rot(tags.get('rot', 0))))
    at.scale(-s if tags.get('flip_h') else s, s)
    at.translate(-iw / 2.0, -ih / 2.0)
    if alpha < 1.0:
        g2.setComposite(AlphaComposite.getInstance(AlphaComposite.SRC_OVER, alpha))
    g2.drawImage(bi, at, None)
    _draw_erased(g2, at, bi, tags)
    g2.dispose()


class ImageView(JPanel):
    """The current image. Every frame is composed off screen and copied to
    the screen in one piece; the snap tool's crosshair and line are drawn
    over it, so moving the mouse does not compose the frame again."""
    M = 8
    PV_MAX = 240       # export preview: longest side of the image, screen px

    def __init__(self, win):
        JPanel.__init__(self)
        self.win = win
        self._stale = True
        self._frame = None
        self.frame_s = None      # screen px per original px (normal view)
        self.fit = None          # (x, y) image center ('Select top placement' view)
        self.mouse = None        # last mouse point while a snap tool is on
        self.pv_rect = self.pv_close = None
        self.setBackground(BG)
        self.setFocusable(True)
        self.setOpaque(True)

    def repaint(self, *a):
        # any repaint asked for: the frame is composed again
        self._stale = True
        JPanel.repaint(self, *a)

    def overlay_repaint(self):
        """Mouse moves of the snap tool: the composed frame is reused."""
        JPanel.repaint(self)

    def paintComponent(self, g):
        w, h = self.getWidth(), self.getHeight()
        if w <= 0 or h <= 0:
            return
        t = g.getTransform()                    # HiDPI: compose at device pixels
        sx, sy = max(1.0, abs(t.getScaleX())), max(1.0, abs(t.getScaleY()))
        pw, ph = int(math.ceil(w * sx)), int(math.ceil(h * sy))
        fr = self._frame
        if self._stale or fr is None or fr.getWidth() != pw or fr.getHeight() != ph:
            fr = BufferedImage(pw, ph, BufferedImage.TYPE_INT_RGB)
            fg = fr.createGraphics()
            fg.scale(sx, sy)
            try:
                self._compose(fg, fr, w, h)
            finally:
                fg.dispose()
            self._frame, self._stale = fr, False
        g.drawImage(fr, 0, 0, w, h, None)
        self._overlay(g, w, h)

    def _compose(self, g2, fr, w, h):
        g2.setColor(BG)
        g2.fillRect(0, 0, w, h)
        self.frame_s = self.fit = None
        self.pv_rect = self.pv_close = None
        win = self.win
        if not win.items:
            return
        g2.setRenderingHint(RenderingHints.KEY_INTERPOLATION,
                            RenderingHints.VALUE_INTERPOLATION_BILINEAR)
        g2.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        m = self.M
        it = win.items[win.cur]
        bi = win.cache_get(it.key)
        s = win.display_scale(w - 2 * m, h - 2 * m)
        if not bi or s is None:
            g2.setColor(Color(170, 170, 170))
            g2.setFont(Font("SansSerif", Font.PLAIN, 16))
            g2.drawString("cannot open this file" if bi is False else "loading...",
                          w // 2 - 40, h // 2)
        elif win.snap_mode() == SNAP_TOP:
            # the whole image, fitted to the view, for the one click
            draw_oriented(g2, bi, it.tags, m, m, w - 2 * m, h - 2 * m)
            self.fit = (w / 2.0, h / 2.0)
            lut = win.display_lut()
            if lut is not None:
                LookupOp(lut, None).filter(fr, fr)
        else:
            draw_top_center(g2, bi, it.tags, win.bi_scale(it, bi, s), w, m,
                            ox=it.tags.get('dx', 0) * s, oy=it.tags.get('dy', 0) * s)
            if win.ghost.isSelected():
                idx = win.sample_idx()
                k = idx.index(win.cur)
                if k > 0:
                    p = win.items[idx[k - 1]]
                    pb = win.cache_get(p.key)
                    if pb:
                        draw_top_center(g2, pb, p.tags, win.bi_scale(p, pb, s), w, m, 0.35,
                                        p.tags.get('dx', 0) * s, p.tags.get('dy', 0) * s)
            lut = win.display_lut()
            if lut is not None:                 # global brightness: one lookup table
                LookupOp(lut, None).filter(fr, fr)
            fw, fh = oc.oriented_size(bi.getWidth(), bi.getHeight(), it.tags)
            cy = m + win.guide_y * s if win.guide_y is not None else \
                m + fh * win.bi_scale(it, bi, s) / 2.0
            self.guide_cy, self.guide_s = cy, s
            self.frame_s = s
            self._guides(g2, w, h, cy)
        self._preview_box(g2, w, h)
        g2.setFont(Font("SansSerif", Font.BOLD, 15))
        x = 14
        if it.tags.get('flip_h'):
            x = self._badge(g2, "FLIPPED", C_MOD, x)
        r = oc.norm_rot(it.tags.get('rot', 0))
        if r:
            x = self._badge(g2, "R%g" % r, C_MOD, x)
        if it.tags.get('dx') or it.tags.get('dy'):
            x = self._badge(g2, "X%+d Y%+d" % (it.tags.get('dx', 0), it.tags.get('dy', 0)), C_MOD, x)
        if it.reordered():
            x = self._badge(g2, "#%s (was %s)" % (it.nnn, it.orig_nnn), C_MOD, x)
        if oc.has_erase(it.tags):
            x = self._badge(g2, "ERASED %d" % oc.erase_count(it.tags), C_MOD, x)
        if it.validated:
            self._badge(g2, "VALIDATED", C_VALID, x)

    # ---------------------------------------------------------- export preview
    def _preview_box(self, g2, w, h):
        pv = self.win.preview_image()
        if pv is None:
            return
        pbi, text = pv if isinstance(pv, tuple) else (None, pv)
        g2 = g2.create()
        g2.setFont(Font("SansSerif", Font.PLAIN, 11))
        fm = g2.getFontMetrics()
        head = 18
        iw, ih = (pbi.getWidth(), pbi.getHeight()) if pbi else (180, 40)
        bw = max(iw, fm.stringWidth(text) + 26) + 12
        bh = ih + head + 10
        x, y = 10, h - bh - 10
        g2.setColor(Color(12, 12, 12, 225))
        g2.fillRoundRect(x, y, bw, bh, 8, 8)
        g2.setColor(Color(110, 110, 110))
        g2.drawRoundRect(x, y, bw, bh, 8, 8)
        g2.setColor(Color(215, 215, 215))
        g2.drawString(text, x + 7, y + 13)
        cx = x + bw - 17                                  # hide button
        g2.setFont(Font("SansSerif", Font.BOLD, 14))
        g2.drawString(unichr(0xD7), cx + 3, y + 14)
        self.pv_close = Rectangle(cx, y + 1, 16, 16)
        if pbi:
            px, py = x + (bw - iw) // 2, y + head + 4
            g2.drawImage(pbi, px, py, None)
            g2.setColor(Color(90, 90, 90))                # the file's edge
            g2.drawRect(px - 1, py - 1, iw + 1, ih + 1)
        self.pv_rect = Rectangle(x, y, bw, bh)
        g2.dispose()

    # ---------------------------------------------------------- snap tool
    def _overlay(self, g, w, h):
        win = self.win
        if win.eraser_on() and win.items:
            self._eraser_overlay(g, w, h)
            return
        mode = win.snap_mode()
        if not mode or not win.items:
            return
        g2 = g.create()
        g2.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        p = self.mouse
        if p is not None:                                  # crosshair over the whole view
            g2.setColor(Color(255, 214, 60, 150))
            g2.setStroke(BasicStroke(1.0))
            g2.draw(Line2D.Double(0, p.y + 0.5, w, p.y + 0.5))
            g2.draw(Line2D.Double(p.x + 0.5, 0, p.x + 0.5, h))
        g2.setColor(C_SNAP)
        g2.setStroke(BasicStroke(2.0))
        a = None
        if mode == SNAP_TOP and self.fit is not None:
            a = self.fit                                   # rotation center
        elif win.snap_pts and self.frame_s:
            fx, fy = win.snap_pts[0]
            a = (w / 2.0 + fx * self.frame_s, self.M + fy * self.frame_s)
        if a is not None:
            g2.draw(Ellipse2D.Double(a[0] - 5, a[1] - 5, 10, 10))
            if p is not None:
                g2.draw(Line2D.Double(a[0], a[1], p.x, p.y))
        hint = win.snap_hint()
        if hint:
            self._tool_hint(g2, hint, w, h)
        g2.dispose()

    def _tool_hint(self, g2, hint, w, h):
        """The snap / eraser hint, bottom center, out of the way of the image."""
        g2.setFont(Font("SansSerif", Font.BOLD, 13))
        tw = g2.getFontMetrics().stringWidth(hint)
        y = h - 32
        g2.setColor(Color(0, 0, 0, 170))
        g2.fillRoundRect((w - tw) // 2 - 8, y, tw + 16, 22, 8, 8)
        g2.setColor(C_SNAP)
        g2.drawString(hint, (w - tw) // 2, y + 16)

    def _eraser_overlay(self, g, w, h):
        g2 = g.create()
        g2.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON)
        p = self.mouse
        if p is not None and self.frame_s:
            d = self.win.eraser_px()
            g2.setStroke(BasicStroke(1.5))
            g2.setColor(Color(0, 0, 0, 160))
            g2.draw(Ellipse2D.Double(p.x - d / 2.0 - 1, p.y - d / 2.0 - 1, d + 2, d + 2))
            g2.setColor(C_SNAP)
            g2.draw(Ellipse2D.Double(p.x - d / 2.0, p.y - d / 2.0, d, d))
        self._tool_hint(g2, self.win.eraser_hint(), w, h)
        g2.dispose()

    def _guides(self, g2, w, h, cy):
        """Grid and center lines through (view center, cy). cy = the
        dragged horizontal line, or the center of the current image."""
        win = self.win
        cx = w / 2.0
        g2 = g2.create()
        g2.setStroke(BasicStroke(1.0))
        if win.grid_cb.isSelected():
            g2.setColor(C_GRID)
            k = -int(cx // GRID_PX)
            while cx + k * GRID_PX <= w:
                x = cx + k * GRID_PX
                g2.draw(Line2D.Double(x, 0, x, h)); k += 1
            k = -int(cy // GRID_PX)
            while cy + k * GRID_PX <= h:
                y = cy + k * GRID_PX
                g2.draw(Line2D.Double(0, y, w, y)); k += 1
        if win.axis_cb.isSelected():
            g2.setColor(C_AXIS)
            g2.draw(Line2D.Double(cx, 0, cx, h))
            g2.draw(Line2D.Double(0, cy, w, cy))
        g2.dispose()

    def _badge(self, g2, text, col, x):
        fm = g2.getFontMetrics()
        tw = fm.stringWidth(text)
        g2.setColor(col)
        g2.fillRoundRect(x, 12, tw + 14, 24, 8, 8)
        g2.setColor(Color.BLACK)
        g2.drawString(text, x + 7, 30)
        return x + tw + 22


# ==============================================================
# Window
# ==============================================================

class OrienterWindow(JFrame):

    def __init__(self, items, base, mode, root=None, proj=None):
        JFrame.__init__(self, "Section Orienter - " + os.path.basename(base))
        # keep each sample contiguous (first-appearance order), series
        # order inside a sample -> Left/Right walks sample by sample
        first = {}
        for k, it in enumerate(items):
            first.setdefault(it.sample, k)
        items = sorted(items, key=lambda it: first[it.sample])
        self._sync_box = False
        self.items, self.base, self.mode = items, base, mode
        self.root, self.proj = root, proj
        self.cur = 0
        self.anchor = None
        self.sel = None              # (a, b) global index range or None
        self.history = []
        self.snap_pts = []           # first point of a two-click snap (original px)
        self._dims0 = {}             # key -> (w, h) of files[0]: the export's common box
        self._dims_busy = False
        self._pv_key = self._pv = None
        self._run = None           # 'angle' / 'move': a run of steps shares one undo
        self.dirty = False
        self.kinds = oc.preview_kinds(items, base)
        self.samples = oc.samples_in_order(items)
        self._by_sample = {}
        for i, it in enumerate(items):
            self._by_sample.setdefault(it.sample, []).append(i)
        self._cache, self._meta = {}, {}
        self._sample_of = dict((it.key, it.sample) for it in items)
        self._lock = threading.Condition()
        self._gen = 0
        self._alive = True
        self.keys = dict((a, Prefs.get(PREF + a, d)) for a, _l, d in ACTIONS)
        for a, old in OLD_DEFAULTS.items():
            if self.keys[a] == old:
                self.keys[a] = [d for b, _l, d in ACTIONS if b == a][0]
        self._build()
        self._bind_keys()
        self.setDefaultCloseOperation(JFrame.DO_NOTHING_ON_CLOSE)
        win = self
        class WC(WindowAdapter):
            def windowClosing(_s, e): win._close()
        self.addWindowListener(WC())
        self.setSize(1400, 1000)
        self.setLocationRelativeTo(None)
        self._busy = set()           # keys / samples being loaded by a worker
        self._sprog = None           # [sample, progress dialog, {key: bytes left}]
        self._sp_once = False
        for k in range(max(1, min(LOAD_THREADS, Runtime.getRuntime().availableProcessors()))):
            t = threading.Thread(target=self._loader)
            t.setDaemon(True)
            t.start()
        self.setVisible(True)
        self.goto(0)

    # ---------------------------------------------------------- layout
    def _build(self):
        win = self
        gy = Prefs.get(PREF_GUIDE, -1.0)
        self.guide_y = gy if gy >= 0.0 else None
        c = self.getContentPane()
        c.setLayout(BorderLayout())
        top = JPanel(BorderLayout())
        top.setBackground(BG)
        self.strip = Strip(self)
        top.add(self.strip, BorderLayout.NORTH)
        self.info = InfoLabel(" ")
        self.info.setVerticalAlignment(SwingConstants.TOP)
        self.info.setForeground(Color(235, 235, 235))
        self.info.setFont(Font("SansSerif", Font.PLAIN, 15))
        self.info.setBorder(BorderFactory.createEmptyBorder(4, 10, 6, 10))
        self.counts = JLabel(" ")
        self.counts.setForeground(Color(170, 170, 170))
        self.counts.setFont(Font("SansSerif", Font.PLAIN, 13))
        self.counts.setBorder(BorderFactory.createEmptyBorder(4, 10, 6, 12))
        row = JPanel(BorderLayout())
        row.setBackground(BG)
        row.add(self.info, BorderLayout.CENTER)
        row.add(self.counts, BorderLayout.EAST)
        top.add(row, BorderLayout.SOUTH)
        self.view = ImageView(self)
        tools = self._build_tools()          # needs self.view (ghost repaint)
        north = JPanel(BorderLayout())
        north.add(self._build_topbar(), BorderLayout.NORTH)
        north.add(top, BorderLayout.CENTER)
        c.add(north, BorderLayout.NORTH)
        self.view.setFocusable(True)
        view = self.view
        class _TakeFocus(MouseAdapter):
            def mousePressed(_s, e):
                view.requestFocusInWindow()   # leave the angle field
        self.view.addMouseListener(_TakeFocus())
        class _Guide(MouseAdapter):
            def _near(_s, e):
                cy = getattr(view, 'guide_cy', None)
                return (cy is not None and abs(e.getY() - cy) <= 5 and not win.snap_mode() and
                        not win.eraser_on() and
                        (win.grid_cb.isSelected() or win.axis_cb.isSelected()))
            def mousePressed(_s, e):
                _s.drag = _s._near(e)
            def mouseDragged(_s, e):
                sc = getattr(view, 'guide_s', None)
                if getattr(_s, 'drag', False) and sc:
                    win.guide_y = max(0.0, float(e.getY() - ImageView.M) / sc)
                    view.repaint()
            def mouseReleased(_s, e):
                if getattr(_s, 'drag', False):
                    _s.drag = False
                    Prefs.set(PREF_GUIDE, win.guide_y)
            def mouseMoved(_s, e):
                if win.snap_mode() or win.eraser_on():
                    return                    # crosshair stays
                view.setCursor(Cursor.getPredefinedCursor(
                    Cursor.N_RESIZE_CURSOR if _s._near(e) else Cursor.DEFAULT_CURSOR))
            def mouseClicked(_s, e):
                if e.getClickCount() == 2 and _s._near(e):   # back to the image center
                    win.guide_y = None
                    Prefs.set(PREF_GUIDE, -1)
                    view.repaint()
        g = _Guide()
        self.view.addMouseListener(g)
        self.view.addMouseMotionListener(g)
        class _Snap(MouseAdapter):       # snap points; the preview box's hide button
            def mousePressed(_s, e):
                if not SwingUtilities.isLeftMouseButton(e):
                    return
                pt = e.getPoint()
                if view.pv_close is not None and view.pv_close.contains(pt):
                    win.preview_cb.setSelected(False)
                    view.repaint()
                    return
                if view.pv_rect is not None and view.pv_rect.contains(pt):
                    return
                if win.eraser_on():
                    win.erase_begin(e.getX(), e.getY())
                elif win.snap_mode():
                    win.snap_click(e.getX(), e.getY())
            def mouseReleased(_s, e):
                if win.eraser_on():
                    win.erase_end()
            def mouseMoved(_s, e):
                if win.snap_mode() or win.eraser_on():
                    view.mouse = e.getPoint()
                    view.overlay_repaint()
            def mouseDragged(_s, e):
                if win.eraser_on():
                    view.mouse = e.getPoint()
                    win.erase_drag(e.getX(), e.getY())
                else:
                    _s.mouseMoved(e)
            def mouseExited(_s, e):
                view.mouse = None
                if win.snap_mode() or win.eraser_on():
                    view.overlay_repaint()
        sn = _Snap()
        self.view.addMouseListener(sn)
        self.view.addMouseMotionListener(sn)
        self.strip.addMouseListener(_TakeFocus())
        c.add(self.view, BorderLayout.CENTER)
        c.add(tools, BorderLayout.SOUTH)

    def _build_topbar(self):
        """Show (left); Project + Files (right), placed and worded as in the
        other two tools."""
        bar = JPanel(BorderLayout())
        left = JPanel(FlowLayout(FlowLayout.LEFT, 4, 2))
        left.add(_group("Show", [JLabel("Sample"), self.sample_box,
                                 JLabel(" Preview"), self.kind_box]))
        bar.add(left, BorderLayout.CENTER)
        right = JPanel(FlowLayout(FlowLayout.RIGHT, 4, 2))
        proj = self.mode == "project"
        self.save_lbl = JLabel(spp.saved_text(
            (self.proj or {}).get("modified") if proj else False))
        self.save_lbl.setForeground(Color(90, 90, 90))
        right.add(_group("Memory", cex.memory_widgets()))
        right.add(_group("Project" if proj else "Tags (no project)", [
            self.save_lbl,
            _btn("Save to project" if proj else "Save tags", lambda: self.do("save"),
                 spp.MENU_TXT + "+S")]))
        right.add(_group("Files", [_btn("Export files...", self.open_apply,
                                        "Write the re-oriented section files")]))
        bar.add(right, BorderLayout.EAST)
        return bar

    def _build_tools(self):
        win = self
        p = JPanel(BorderLayout())
        p.setBorder(BorderFactory.createEmptyBorder(2, 4, 0, 4))
        row1 = JPanel(FlowLayout(FlowLayout.LEFT, 4, 2))

        self.sample_box = JComboBox(self.samples)
        self.sample_box.setFocusable(False)
        self.sample_box.addActionListener(_Act(self._jump_sample))
        self.kind_box = JComboBox(self.kinds or ["-"])
        self.kind_box.setFocusable(False)
        self.kind_box.addActionListener(_Act(self._reset_cache))

        # angle: field + 1-degree up / down buttons (hold to repeat)
        self.angle_field = JTextField("0", 4)
        self.angle_field.setHorizontalAlignment(JTextField.RIGHT)
        self.angle_field.setToolTipText("Rotation in degrees, clockwise; Enter applies")
        self.angle_field.addActionListener(_Act(self.angle_typed))
        arrows = JPanel(GridLayout(2, 1, 0, 0))
        for direction, step in ((SwingConstants.NORTH, 1), (SwingConstants.SOUTH, -1)):
            b = BasicArrowButton(direction)
            b.setFocusable(False)
            b.setPreferredSize(Dimension(16, 11))
            b.setToolTipText("%+d degree (hold to repeat)" % step)
            self._repeat(b, lambda s=step: self.angle_step(s))
            arrows.add(b)
        angle = JPanel(BorderLayout(1, 0))
        angle.add(self.angle_field, BorderLayout.CENTER)
        angle.add(arrows, BorderLayout.EAST)
        row1.add(_group("Orientation (selected)", [
            _btn("Flip", lambda: self.do('flip')),
            _btn("90 CCW", lambda: self.do('rot_ccw')),
            _btn("90 CW", lambda: self.do('rot_cw')),
            JLabel(" Angle"), angle, JLabel("deg "),
            _btn("Reset", self.reset, "Clear flip / rotation / move / erasing"),
            _btn("Undo", lambda: self.do('undo'))]))

        # section order inside the sample (fork); the export renames the
        # files to the new numbers. Project mode only (numbers come from step 2)
        can_order = bool(self.items) and all(it.orig_nnn is not None for it in self.items)
        ob = [_btn(unichr(0x25C0) + u" Earlier", lambda: self.move_order(-1),
                   "Move this section one place earlier in its sample"),
              _btn(u"Later " + unichr(0x25B6), lambda: self.move_order(1),
                   "Move this section one place later in its sample")]
        for b in ob:
            b.setEnabled(can_order)
            if not can_order:
                b.setToolTipText("Needs a step-2 export (project mode): the order is the "
                                 "section number in the file names")
        row1.add(_group("Order", ob))

        self.ghost = JCheckBox("Ghost previous", False)
        self.ghost.setFocusable(False)
        self.ghost.addActionListener(_Act(self.view.repaint))
        self.grid_cb = JCheckBox("Grid", False)
        self.axis_cb = JCheckBox("Center lines", False)
        self.axis_cb.setToolTipText("Drag the horizontal line to move it; double-click it to "
                                    "put it back at the image center")
        for cb in (self.grid_cb, self.axis_cb):
            cb.setFocusable(False)
            cb.addActionListener(_Act(self.view.repaint))
        row1.add(_group("Check", [
            _btn("Validate sample", self.validate_sample,
                 "Mark every section of this sample validated"),
            self.ghost, self.grid_cb, self.axis_cb]))
        p.add(row1, BorderLayout.NORTH)

        # middle row (fork): snap point selection + export preview
        rowS = JPanel(FlowLayout(FlowLayout.LEFT, 4, 2))
        self.snap_box = JComboBox(SNAP_MODES)
        self.snap_box.setFocusable(False)
        self.snap_box.setToolTipText(
            "<html>Turn the current image from points you click on it (Esc cancels):<br>"
            "<b>Vertical orient</b>: click two points; they end up one above the other<br>"
            "<b>Horizontal orient</b>: click two points; they end up side by side<br>"
            "<b>Select top placement</b>: the whole image is shown; click the point that "
            "should be at the top</html>")
        self.snap_box.addActionListener(_Act(self._snap_changed))
        rowS.add(_group("Snap point selection", [self.snap_box]))
        self.eraser_tb = JToggleButton("Eraser")
        self.eraser_tb.setFocusable(False)
        self.eraser_tb.setMargin(Insets(2, 7, 2, 7))
        self.eraser_tb.setToolTipText(
            "<html>Drag over the image to erase (artifacts left from cropping).<br>"
            "Erased areas are written as the fill value (black) by Export files...;<br>"
            "the section files themselves are not changed. Undo takes a stroke back.<br>"
            "[ / ] = smaller / larger brush, Esc = eraser off</html>")
        self.eraser_tb.addActionListener(_Act(self._eraser_changed))
        self.eraser_box = JComboBox(["%d px" % d for d in ERASER_SIZES])
        self.eraser_box.setFocusable(False)
        self.eraser_box.setToolTipText("Brush diameter on screen")
        d0 = int(Prefs.get(PREF_ERASER, 20))
        self.eraser_box.setSelectedIndex(ERASER_SIZES.index(d0) if d0 in ERASER_SIZES else 2)
        self.eraser_box.addActionListener(_Act(self._eraser_size_changed))
        rowS.add(_group("Eraser", [self.eraser_tb, JLabel("Diameter"), self.eraser_box,
                                   _btn("Clear", self.erase_clear,
                                        "Remove all erasing of the current (or selected) image(s)")]))
        self.preview_cb = JCheckBox("Show preview", False)
        self.preview_cb.setFocusable(False)
        self.preview_cb.setToolTipText("Small picture, bottom left, of the current section as "
                                       "Export files... would write it")
        self.preview_cb.addActionListener(_Act(self.view.repaint))
        self.pv_mode = JComboBox(PV_MODES)
        self.pv_mode.setFocusable(False)
        self.pv_mode.setToolTipText("The export's 'Same size for all images' setting")
        self.pv_mode.addActionListener(_Act(self.view.repaint))
        rowS.add(_group("Export preview", [self.preview_cb, self.pv_mode]))
        p.add(rowS, BorderLayout.CENTER)


        # second row: global display brightness + key hint
        row2 = JPanel(BorderLayout())
        self.black = JSlider(0, 254, 0)
        self.white = JSlider(1, 255, 255)
        class BL(ChangeListener):
            def stateChanged(_s, e):
                win.view.repaint()
        for sl in (self.black, self.white):
            sl.setFocusable(False)   # arrow keys stay with navigation
            sl.setPreferredSize(Dimension(150, 22))
            sl.addChangeListener(BL())
        bright = JPanel(FlowLayout(FlowLayout.LEFT, 4, 0))
        bright.add(_group("Brightness (all images, screen only)", [
            JLabel("black"), self.black, JLabel("white"), self.white,
            _btn("Auto", self.auto_brightness, "Stretch to the current image (0.35% clipped)"),
            _btn("Reset", self.reset_brightness)]))
        row2.add(bright, BorderLayout.WEST)
        self.hint = JLabel(" ")
        self.hint.setForeground(Color(110, 110, 110))
        self.hint.setBorder(BorderFactory.createEmptyBorder(0, 8, 0, 8))
        row2.add(self.hint, BorderLayout.CENTER)
        keys = JPanel(FlowLayout(FlowLayout.RIGHT, 4, 0))
        keys.add(_btn("Keys...", self.edit_keys, "Change the keyboard shortcuts"))
        row2.add(keys, BorderLayout.EAST)
        p.add(row2, BorderLayout.SOUTH)
        return p

    def _repeat(self, button, fn):
        """Run fn on press, then repeatedly while the button is held."""
        t = Timer(60, _Act(fn))
        t.setInitialDelay(400)
        class M(MouseAdapter):
            def mousePressed(_s, e):
                fn(); t.restart()
            def mouseReleased(_s, e):
                t.stop()
            def mouseExited(_s, e):
                t.stop()
        button.addMouseListener(M())

    def _sync_angle(self):
        if self.items and not self.angle_field.isFocusOwner():
            r = oc.norm_rot(self.items[self.cur].tags.get('rot', 0))
            self.angle_field.setText("%g" % r)

    def angle_step(self, d):
        """+/- 1 degree on every target; one undo step per run of clicks."""
        if not self.items:
            return
        if self._run != 'angle':
            self._push()
            self._run = 'angle'
        self._rotate(dict((id(t), d) for t in self.targets()))
        self._changed()

    def _rotate(self, deltas):
        """Turn each target (deltas: {id(item): degrees CW}) about the 0
        point on screen (vertical center line x dragged / image-center
        horizontal line): its move (dx, dy) turns with it."""
        meta = self._meta.get(self.items[self.cur].sample)
        g = self.guide_y                                    # orig px below the frame top
        for t in self.targets():
            d = deltas.get(id(t), 0)
            if not d:
                continue
            new = oc.norm_rot(t.tags.get('rot', 0) + d)
            if meta is not None and t.key in meta['dims']:
                w, h = meta['dims'][t.key]
                fh = oc.oriented_size(w, h, t.tags)[1]
                fh2 = oc.oriented_size(w, h, {'rot': new})[1]
                gy = g if g is not None else fh / 2.0
                ox, oy = t.tags.get('dx', 0), fh / 2.0 + t.tags.get('dy', 0) - gy
                a = math.radians(d)
                nx = ox * math.cos(a) - oy * math.sin(a)
                ny = ox * math.sin(a) + oy * math.cos(a)
                t.tags['dx'] = round(nx, 2)
                t.tags['dy'] = round(gy + ny - fh2 / 2.0, 2)
            t.tags['rot'] = new

    def move_step(self, a, big):
        """Shift every target by 0.2% (big: 1%) of its oriented size,
        rounded down to whole pixels (at least 1)."""
        if not self.items:
            return
        meta = self._meta.get(self.items[self.cur].sample)
        if meta is None:
            return
        ux, uy = MOVES[a]
        f = 0.01 if big else 0.002
        if self._run != 'move':
            self._push()
            self._run = 'move'
        for t in self.targets():
            w, h = meta['dims'].get(t.key, (1, 1))
            ow, oh = oc.oriented_size(w, h, t.tags)
            t.tags['dx'] = t.tags.get('dx', 0) + ux * max(1, int(ow * f))
            t.tags['dy'] = t.tags.get('dy', 0) + uy * max(1, int(oh * f))
        self._changed()

    def angle_typed(self):
        try:
            a = float(self.angle_field.getText().strip())
        except ValueError:
            self._sync_angle()
            return
        self._push()
        self._rotate(dict((id(t), oc.norm_rot(a - t.tags.get('rot', 0))) for t in self.targets()))
        self._changed()
        self.view.requestFocusInWindow()   # arrow keys back to navigation

    # ---------------------------------------------------------- keys
    def _bind_keys(self):
        rp = self.getRootPane()
        im = rp.getInputMap(JComponent.WHEN_IN_FOCUSED_WINDOW)
        am = rp.getActionMap()
        im.clear()
        im.put(KeyStroke.getKeyStroke("ESCAPE"), "snap_cancel")
        am.put("snap_cancel", _KeyAct(self.snap_cancel))
        im.put(KeyStroke.getKeyStroke("pressed OPEN_BRACKET"), "eraser_smaller")
        am.put("eraser_smaller", _KeyAct(lambda: self.eraser_step(-1)))
        im.put(KeyStroke.getKeyStroke("pressed CLOSE_BRACKET"), "eraser_larger")
        am.put("eraser_larger", _KeyAct(lambda: self.eraser_step(1)))
        for a, _l, _d in ACTIONS:
            ks = parse_ks(self.keys.get(a))
            if ks is not None:
                im.put(ks, a)
                am.put(a, _KeyAct(lambda a=a: self.do(a)))
                if a in MOVES:
                    big = KeyStroke.getKeyStroke(ks.getKeyCode(),
                                                 ks.getModifiers() | InputEvent.SHIFT_DOWN_MASK)
                    im.put(big, a + "_big")
                    am.put(a + "_big", _KeyAct(lambda a=a: self.move_step(a, True)))
        shown = ('prev', 'next', 'validate', 'flip', 'ang_ccw', 'ang_cw', 'prev_sample', 'next_sample')
        mv = "".join(key_text(self.keys.get(a)) for a in ('mv_up', 'mv_left', 'mv_down', 'mv_right'))
        self.hint.setText("   ".join(["%s: %s" % (key_text(self.keys.get(a)), l)
                                      for a, l, _d in ACTIONS if a in shown] +
                                     ["%s: move (Shift x5)" % mv]))

    def edit_keys(self):
        dlg = JDialog(self, "Key bindings", True)
        dlg.setSize(460, 420)
        dlg.setLocationRelativeTo(self)
        model = cex._ROModel(["Action", "Key"], 0)
        new = dict(self.keys)
        def fill():
            model.setRowCount(0)
            for a, l, _d in ACTIONS:
                model.addRow([l, key_text(new.get(a))])
        fill()
        t = JTable(model)
        t.setSelectionMode(ListSelectionModel.SINGLE_SELECTION)
        dlg.getContentPane().add(JScrollPane(t), BorderLayout.CENTER)
        msg = JLabel("  Select an action, press Change, then press the new key.")
        def change():
            r = t.getSelectedRow()
            if r < 0:
                return
            a = ACTIONS[r][0]
            cap = JDialog(dlg, "Press a key", True)
            cap.setSize(300, 110)
            cap.setLocationRelativeTo(dlg)
            lbl = JLabel("  Press the new key for: " + ACTIONS[r][1])
            cap.getContentPane().add(lbl)
            class K(KeyAdapter):
                def keyPressed(_s, e):
                    if e.getKeyCode() in (KeyEvent.VK_SHIFT, KeyEvent.VK_CONTROL,
                                          KeyEvent.VK_ALT, KeyEvent.VK_META):
                        return
                    s = ks_string(KeyStroke.getKeyStrokeForEvent(e))
                    for b, _l, _d in ACTIONS:      # a key does one thing
                        if b != a and new.get(b) == s:
                            new[b] = ""
                    new[a] = s
                    cap.dispose()
            cap.setFocusable(True)
            cap.addKeyListener(K())
            cap.setVisible(True)
            fill()
            t.setRowSelectionInterval(r, r)
        def defaults():
            for a, _l, d in ACTIONS:
                new[a] = d
            fill()
        def ok():
            self.keys = new
            for a, _l, _d in ACTIONS:
                Prefs.set(PREF + a, new.get(a) or "")
            Prefs.savePreferences()
            self._bind_keys()
            dlg.dispose()
        row = JPanel(FlowLayout(FlowLayout.RIGHT))
        for label, fn in [("Change...", change), ("Defaults", defaults),
                          ("OK", ok), ("Cancel", dlg.dispose)]:
            row.add(_btn(label, fn))
        south = JPanel(BorderLayout())
        south.add(msg, BorderLayout.NORTH)
        south.add(row, BorderLayout.SOUTH)
        dlg.getContentPane().add(south, BorderLayout.SOUTH)
        dlg.setVisible(True)

    # ---------------------------------------------------------- previews
    # Whole samples are held in memory: when a sample is opened, the
    # header sizes of its files give the enclosing box; every image is
    # loaded reduced by an integer factor so that box is <= SAMPLE_PX
    # wide (fast decoder subsampling). Every sample is preloaded: the
    # current one first (nearest images first), then the following ones,
    # then the earlier ones. If memory runs short, only the current and
    # the next sample are kept from then on.
    def _reset_cache(self):
        with self._lock:
            self._gen += 1
            self._cache, self._meta = {}, {}
            self._lock.notifyAll()
        self.refresh()
        if self.items:                      # another preview type: the sample loads again
            self._close_sample_progress()
            self._sample_progress()

    def cache_get(self, key):
        return self._cache.get(key)

    def _want(self):
        with self._lock:
            self._lock.notifyAll()

    def _kind(self):
        return unicode(self.kind_box.getSelectedItem()) if self.kinds else None

    def _file(self, it, kind):
        return oc.preview_file(it, self.base, kind) if kind else it.files[0]

    def _keep_samples(self):
        s = self.items[self.cur].sample
        k = self.samples.index(s)
        order = [s] + self.samples[k + 1:] + self.samples[:k][::-1]
        if not getattr(self, '_mem_capped', False):
            rt = Runtime.getRuntime()
            used = lambda: rt.totalMemory() - rt.freeMemory()
            if used() > MEM_CAP_FRAC * rt.maxMemory():
                System.gc()                   # count live images only, not garbage
            if used() > MEM_CAP_FRAC * rt.maxMemory():
                self._mem_capped = True
                IJ.log("[Orienter] memory is getting full: keeping only the current "
                       "and the next sample in memory")
        return order[:2] if getattr(self, '_mem_capped', False) else order

    def display_scale(self, bw, bh):
        """Screen px per ORIGINAL px, the same for every image of the
        sample: the box enclosing all (oriented) images fits the view."""
        it = self.items[self.cur]
        meta = self._meta.get(it.sample)
        if meta is None or bw <= 0 or bh <= 0:
            return None
        ew = eh = 1.0
        for i in self._by_sample[it.sample]:
            x = self.items[i]
            w, h = meta['dims'].get(x.key, (1, 1))
            q = round(x.tags.get('rot', 0) / 90.0) * 90.0   # 1-degree turns keep the zoom
            ow, oh = oc.oriented_size(w, h, {'rot': q})
            ew, eh = max(ew, ow), max(eh, oh)
        return min(bw / ew, bh / eh)

    def bi_scale(self, it, bi, S):
        """Screen px per cached-image px for this item."""
        meta = self._meta.get(it.sample)
        w0 = meta['dims'].get(it.key, (bi.getWidth(), 1))[0] if meta else bi.getWidth()
        return S * float(w0) / max(1, bi.getWidth())

    # ---------------------------------------------------------- brightness
    def display_lut(self):
        """Global display range (black / white points on 0-255), applied
        to every image on screen only. None = identity."""
        b, w = self.black.getValue(), self.white.getValue()
        if b <= 0 and w >= 255:
            return None
        if w <= b:
            w = b + 1
        key = (b, w)
        if getattr(self, '_lut_key', None) != key:
            t = zeros(256, 'b')
            for v in range(256):
                o = int(round((v - b) * 255.0 / (w - b)))
                o = 0 if o < 0 else (255 if o > 255 else o)
                t[v] = o - 256 if o > 127 else o
            self._lut, self._lut_key = ByteLookupTable(0, t), key
        return self._lut

    def auto_brightness(self):
        bi = self.cache_get(self.items[self.cur].key)
        if not bi:
            return
        from ij import ImagePlus
        ip = ImagePlus("", bi).getProcessor().convertToByte(False)
        h = ip.getHistogram()
        total = float(sum(h))
        lo_t, hi_t, run, lo, hi = total * 0.0035, total * 0.9965, 0, 0, 255
        for v in range(256):
            run += h[v]
            if run <= lo_t: lo = v
            if run <= hi_t: hi = v
        self.black.setValue(lo)
        self.white.setValue(max(lo + 1, hi))

    def reset_brightness(self):
        self.black.setValue(0)
        self.white.setValue(255)

    def loaded_in_sample(self):
        idx = self.sample_idx()
        return sum(1 for i in idx if self.items[i].key in self._cache), len(idx)

    def _loader(self):
        while self._alive:
            with self._lock:
                gen, kind = self._gen, self._kind()
                keep = self._keep_samples()
                for key in list(self._cache):
                    if self._sample_of[key] not in keep:
                        del self._cache[key]
                for s in list(self._meta):
                    if s not in keep:
                        del self._meta[s]
                job = None
                for s in keep:
                    if s not in self._meta:
                        if ('meta', s) in self._busy:
                            continue          # another worker reads its sizes
                        job = ('meta', s)
                        break
                    idx = self._by_sample[s]
                    if s == keep[0]:          # nearest first, ahead before behind
                        cur = self.cur
                        idx = sorted(idx, key=lambda i: abs(i - cur) + (0.5 if i < cur else 0))
                    miss = [i for i in idx if self.items[i].key not in self._cache
                            and self.items[i].key not in self._busy]
                    if miss:
                        job = ('img', miss[0])
                        break
                if job is None:
                    self._lock.wait(1.0)
                    continue
                self._busy.add(('meta', job[1]) if job[0] == 'meta' else self.items[job[1]].key)
            try:
                self._run_job(job, gen, kind)
            finally:
                with self._lock:
                    self._busy.discard(('meta', job[1]) if job[0] == 'meta'
                                       else self.items[job[1]].key)
                    self._lock.notifyAll()

    def _run_job(self, job, gen, kind):
            if job[0] == 'meta':
                s = job[1]
                dims = {}
                for i in self._by_sample[s]:
                    it = self.items[i]
                    try:
                        dims[it.key] = oc.image_dims(self._file(it, kind))
                    except Exception as e:
                        IJ.log("[Orienter] size of %s: %s" % (it.label, e))
                        dims[it.key] = (1, 1)
                envw = max([w for w, h in dims.values()] or [1])
                n = max(1, int(math.ceil(envw / float(SAMPLE_PX))))
                with self._lock:
                    if gen == self._gen:
                        self._meta[s] = {'dims': dims, 'n': n}
                on_edt(self.refresh)
                return
            i = job[1]
            it = self.items[i]
            meta = self._meta.get(it.sample)
            if meta is None:
                return
            try:
                bi = oc.load_fast(self._file(it, kind), meta['n'])
            except Exception as e:
                IJ.log("[Orienter] load %s: %s" % (it.label, e))
                bi = False
            with self._lock:
                if gen != self._gen:
                    return
                self._cache[it.key] = bi
            sp = self._sprog
            if sp and it.sample == sp[0]:
                sp[1].eta.add(sp[2].pop(it.key, 0))
                on_edt(self._sample_progress_step)
            if it.sample == self.items[self.cur].sample:
                n, tot = self.loaded_in_sample()
                if abs(i - self.cur) <= 1 or n % 5 == 0 or n == tot:
                    on_edt(self.refresh)

    # ---------------------------------------------------------- sample loading progress
    def _sample_progress(self):
        """Opening a sample that is not in memory yet: a progress window
        (count, bar, time left from the file sizes) until all its images are
        loaded, so the sample then shows complete."""
        s = self.items[self.cur].sample
        n, tot = self.loaded_in_sample()
        sp = self._sprog
        if sp and sp[0] == s:
            return
        self._close_sample_progress()
        if n >= tot:
            return
        kind = self._kind()
        weights = {}
        for i in self._by_sample[s]:
            it = self.items[i]
            if it.key not in self._cache:
                try:
                    weights[it.key] = os.path.getsize(self._file(it, kind))
                except OSError:
                    weights[it.key] = 1
        prog = cex.ProgressDialog(self, u"Loading sample %s" % s, tot)
        prog.eta.set_total(sum(weights.values()))
        self._sprog = [s, prog, weights]
        prog.update(n, u"Loading images %d / %d" % (n, tot))
        prog.setVisible(True)

    def _sample_progress_step(self):
        sp = self._sprog
        if not sp:
            return
        s, prog = sp[0], sp[1]
        if prog.cancelled or self.items[self.cur].sample != s:
            self._close_sample_progress()            # loading goes on in the background
            return
        n, tot = self.loaded_in_sample()
        if n >= tot:
            self._close_sample_progress()
            self.refresh()
        else:
            prog.update(n, u"Loading images %d / %d" % (n, tot))

    def _close_sample_progress(self):
        sp, self._sprog = self._sprog, None
        if sp:
            sp[1].dispose()

    # ---------------------------------------------------------- navigation
    def sample_idx(self):
        if not self.items:
            return []
        return self._by_sample[self.items[self.cur].sample]

    def selection_range(self):
        if self.sel is None:
            return None
        a, b = self.sel
        return set(range(a, b + 1))

    def goto(self, i, keep_sel=False):
        if not (0 <= i < len(self.items)):
            return
        old_sample = self.items[self.cur].sample if self.items else None
        self.cur = i
        self._run = None
        self.snap_pts = []
        if not keep_sel:
            self.sel, self.anchor = None, None
        s = self.items[i].sample
        if s != old_sample or self.sample_box.getSelectedItem() != s:
            self._sync_box = True
            self.sample_box.setSelectedItem(s)
            self._sync_box = False
        self._want()
        self.refresh()
        if s != old_sample or not self._sp_once:
            self._sp_once = True
            self._sample_progress()

    def _jump_sample(self):
        if getattr(self, '_sync_box', False):
            return
        s = self.sample_box.getSelectedItem()
        if s in self._by_sample and self.items[self.cur].sample != s:
            self.goto(self._by_sample[s][0])

    def click_cell(self, i, shift):
        if shift:
            a = self.anchor if self.anchor is not None else self.cur
            self.sel = (min(a, i), max(a, i))
            self.anchor = a
            self.goto(i, keep_sel=True)
        else:
            self.anchor = i
            self.goto(i)
        self.view.requestFocusInWindow()

    def targets(self):
        r = self.selection_range()
        if r and len(r) > 1:
            return [self.items[i] for i in sorted(r)]
        return [self.items[self.cur]] if self.items else []

    def refresh(self):
        if not self.items:
            return
        it = self.items[self.cur]
        idx = self.sample_idx()
        k = idx.index(self.cur) + 1
        f = oc.preview_file(it, self.base, unicode(self.kind_box.getSelectedItem())) \
            if self.kinds else it.files[0]
        parts = []
        if it.tags.get('flip_h'):
            parts.append("flipped")
        r0 = oc.norm_rot(it.tags.get('rot', 0))
        if r0:
            parts.append("rotated %g&deg;" % r0)
        if it.tags.get('dx') or it.tags.get('dy'):
            parts.append("moved x %+d, y %+d px" % (it.tags.get('dx', 0), it.tags.get('dy', 0)))
        if it.reordered():
            parts.append("number %s (was %s)" % (it.nnn, it.orig_nnn))
        if oc.has_erase(it.tags):
            parts.append("erased (%d stroke%s)" % (oc.erase_count(it.tags),
                                                   "" if oc.erase_count(it.tags) == 1 else "s"))
        if oc.has_center(it.tags):
            parts.append("centered on the snap line")
        tags = ", ".join(parts) or "no change"
        r = self.selection_range()
        selt = ("   |   %d selected" % len(r)) if r and len(r) > 1 else ""
        flash = getattr(self, '_flash', None)
        if flash:
            selt += " &nbsp;&nbsp;<span style='color:#ffc83c'>%s</span>" % flash
            self._flash = None
        self.info.setText(
            "<html><b>%s</b> &nbsp;&nbsp; sample <b>%s</b> &nbsp; %d / %d &nbsp;"
            "<span style='color:#999999'>(overall %d / %d)</span> &nbsp;&nbsp; %s &nbsp;&nbsp; %s%s</html>" % (
                os.path.splitext(os.path.basename(f))[0], it.sample, k, len(idx),
                self.cur + 1, len(self.items),
                "<span style='color:#eb9128'>%s</span>" % tags if it.modified() else tags,
                "<span style='color:#3caf5f'>validated</span>" if it.validated
                else "<span style='color:#999999'>not validated</span>", selt))
        sv = sum(1 for i in idx if self.items[i].validated)
        sm = sum(1 for i in idx if self.items[i].modified())
        tv = sum(1 for x in self.items if x.validated)
        nl, nt = self.loaded_in_sample()
        load = ("loading %d/%d   |   " % (nl, nt)) if nl < nt else ""
        self.counts.setText("%sthis sample: validated %d/%d, modified %d   |   all: validated %d/%d" % (
            load, sv, len(idx), sm, tv, len(self.items)))
        self._sync_angle()
        self.strip.repaint()
        self.view.repaint()

    # ---------------------------------------------------------- actions
    def do(self, a):
        if a in ('prev', 'next'):
            # stays inside the sample; Page Up / Down change sample
            idx = self.sample_idx()
            k = idx.index(self.cur) + (1 if a == 'next' else -1)
            if 0 <= k < len(idx):
                self.goto(idx[k])
            else:
                self._flash = ("last" if a == 'next' else "first") + \
                    " section  (%s / %s: other sample)" % (
                        key_text(self.keys.get('prev_sample')),
                        key_text(self.keys.get('next_sample')))
                self.refresh()
        elif a in ('prev_sample', 'next_sample'):
            k = self.samples.index(self.items[self.cur].sample) + \
                (1 if a == 'next_sample' else -1)
            if 0 <= k < len(self.samples):
                self.goto(self._by_sample[self.samples[k]][0])
        elif a == 'validate':
            ts = self.targets()
            v = not all(t.validated for t in ts)
            self._push()
            for t in ts:
                t.validated = v
            self._changed()
        elif a == 'flip':
            self._push()
            # mirror the image as shown (after its rotation, about the vertical
            # center line): flip-then-rotate storage needs the angle and the
            # left-right move negated, so an aligned midline stays aligned
            for t in self.targets():
                t.tags['flip_h'] = not t.tags.get('flip_h')
                t.tags['rot'] = oc.norm_rot(-t.tags.get('rot', 0))
                t.tags['dx'] = -t.tags.get('dx', 0)
            self._changed()
        elif a in MOVES:
            self.move_step(a, False)
        elif a in ('ang_cw', 'ang_ccw'):            # same as the 1-degree arrow buttons
            self.angle_step(1 if a == 'ang_cw' else -1)
        elif a in ('rot_cw', 'rot_ccw'):
            d = 90 if a == 'rot_cw' else -90
            self._push()
            self._rotate(dict((id(t), d) for t in self.targets()))
            self._changed()
        elif a == 'undo':
            self.undo()
        elif a == 'save':
            self.save()

    def reset(self):
        self._push()
        for t in self.targets():
            t.tags = dict(oc.IDENTITY)
        self._changed()

    def validate_sample(self):
        self._push()
        for i in self.sample_idx():
            self.items[i].validated = True
        self._changed()

    def _push(self):
        self._run = None
        # the order too: the arrow buttons move items in self.items
        self.history.append((list(self.items),
                             [(dict(it.tags), it.validated, it.nnn) for it in self.items]))
        del self.history[:-200]

    def undo(self):
        if not self.history:
            return
        self._run = None
        cur = self.items[self.cur]
        order, snap = self.history.pop()
        self.items[:] = order
        for it, (t, v, n) in zip(self.items, snap):
            it.tags, it.validated, it.nnn = dict(t), v, n
        if self.items[self.cur] is not cur:      # undone move: stay on the same section
            self.cur = self.items.index(cur)
            self.sel, self.anchor = None, None
        self._changed()

    # ---------------------------------------------------------- snap point selection
    def snap_mode(self):
        b = getattr(self, 'snap_box', None)
        return b.getSelectedIndex() if b is not None else 0

    def snap_hint(self):
        mode = self.snap_mode()
        if mode == SNAP_TOP:
            return "Select top placement: click the point that should be at the top   (Esc: off)"
        if mode in (SNAP_V, SNAP_H):
            what = "above each other" if mode == SNAP_V else "side by side"
            if self.snap_pts:
                return "Click the second point (the two end up %s)   (Esc: cancel)" % what
            return "%s: click the first point   (Esc: off)" % SNAP_MODES[mode]
        return None

    def _snap_changed(self):
        self.snap_pts = []
        if self.snap_mode() and self.eraser_on():
            self.eraser_tb.setSelected(False)
        self.view.setCursor(Cursor.getPredefinedCursor(
            Cursor.CROSSHAIR_CURSOR if self.snap_mode() else Cursor.DEFAULT_CURSOR))
        self.view.repaint()
        self.view.requestFocusInWindow()

    def snap_cancel(self):
        """Esc: drop the first point, else turn the tool (or the eraser) off."""
        if self.eraser_on():
            self.eraser_tb.setSelected(False)
            self._eraser_changed()
        elif self.snap_pts:
            self.snap_pts = []
            self.view.overlay_repaint()
        elif self.snap_mode():
            self.snap_box.setSelectedIndex(0)

    def snap_click(self, x, y):
        """A click of the snap tool at view point (x, y)."""
        mode = self.snap_mode()
        if not mode or not self.items:
            return
        it = self.items[self.cur]
        meta = self._meta.get(it.sample)
        if meta is None or it.key not in meta['dims']:
            return
        v = self.view
        if mode == SNAP_TOP:
            if v.fit is None:
                return
            vx, vy = x - v.fit[0], y - v.fit[1]
            if math.hypot(vx, vy) < 3:
                return
            # turn about the image center until that point is straight above it
            d = oc.norm_rot(-90.0 - math.degrees(math.atan2(vy, vx)))
            self._push()
            self._turn(it, d, None)
            self._flash = u"turned %+.1f&deg;: the point is at the top" % d
            self._changed()
            return
        s = v.frame_s
        if not s:
            return
        fx, fy = (x - v.getWidth() / 2.0) / s, (y - ImageView.M) / s   # original px
        if not self.snap_pts:
            self.snap_pts = [(fx, fy)]
            v.overlay_repaint()
            return
        ax, ay = self.snap_pts[0]
        self.snap_pts = []
        vx, vy = fx - ax, fy - ay
        if math.hypot(vx, vy) * s < 3:
            self._flash = "the two points are the same: click two different points"
            self.refresh()
            return
        # smallest turn that makes the line vertical (or horizontal), about its middle
        target = 90.0 if mode == SNAP_V else 0.0
        d = (target - math.degrees(math.atan2(vy, vx)) + 90.0) % 180.0 - 90.0
        q = ((ax + fx) / 2.0, (ay + fy) / 2.0)
        if mode == SNAP_V:   # the middle in image px, before the turn changes the mapping
            w0, h0 = meta['dims'][it.key]
            cx, cy = self._to_image(it, v.getWidth() / 2.0 + q[0] * s, ImageView.M + q[1] * s)
        self._push()
        self._turn(it, d, q)
        if mode == SNAP_V:
            # the line through the points becomes the vertical center line;
            # the own-box export is padded to keep it there (oc.center_pad)
            it.tags['dx'] = round(it.tags.get('dx', 0) - q[0], 2)
            it.tags['center'] = {'w': float(w0), 'h': float(h0),
                                 'x': round(cx, 1), 'y': round(cy, 1)}
            self._flash = u"turned %+.1f&deg;, moved %+d px: the points are above each other, on the center line" % (
                d, int(round(-q[0])))
        else:
            self._flash = u"turned %+.1f&deg;: the points are side by side" % d
        self._changed()

    def _turn(self, it, d, q):
        """Turn it by d degrees clockwise as shown, about the frame point q
        (original px: x from the vertical center line, y from the frame
        top), or about its own center (q None). The move (dx, dy) follows."""
        w, h = self._meta[it.sample]['dims'][it.key]
        rh = oc.oriented_size(w, h, it.tags)[1]
        cx, cy = it.tags.get('dx', 0), rh / 2.0 + it.tags.get('dy', 0)   # image center
        if q is not None:
            a = math.radians(d)
            ox, oy = cx - q[0], cy - q[1]
            cx = q[0] + ox * math.cos(a) - oy * math.sin(a)
            cy = q[1] + ox * math.sin(a) + oy * math.cos(a)
        new = oc.norm_rot(it.tags.get('rot', 0) + d)
        rh2 = oc.oriented_size(w, h, {'rot': new})[1]
        it.tags['rot'] = round(new, 2)
        it.tags['dx'] = round(cx, 2)
        it.tags['dy'] = round(cy - rh2 / 2.0, 2)

    # ---------------------------------------------------------- eraser
    def eraser_on(self):
        tb = getattr(self, 'eraser_tb', None)
        return tb is not None and tb.isSelected()

    def eraser_px(self):
        return ERASER_SIZES[self.eraser_box.getSelectedIndex()]

    def eraser_hint(self):
        s = self.view.frame_s
        img = (" = %d px in the image" % round(self.eraser_px() / s)) if s else ""
        return "Eraser %d px%s: drag over what to remove   ([ / ]: size, Esc: off)" % (
            self.eraser_px(), img)

    def _eraser_changed(self):
        self._stroke = None
        if self.eraser_on() and self.snap_mode():
            self.snap_box.setSelectedIndex(0)          # one tool at a time
        self.view.setCursor(Cursor.getPredefinedCursor(
            Cursor.CROSSHAIR_CURSOR if self.eraser_on() or self.snap_mode() else Cursor.DEFAULT_CURSOR))
        self.view.overlay_repaint()
        self.view.requestFocusInWindow()

    def _eraser_size_changed(self):
        Prefs.set(PREF_ERASER, self.eraser_px())
        self.view.overlay_repaint()

    def eraser_step(self, d):
        k = self.eraser_box.getSelectedIndex() + d
        if 0 <= k < len(ERASER_SIZES):
            self.eraser_box.setSelectedIndex(k)

    def _erase_sig(self, t):
        e = t.get('erase')
        if not e or not e.get('strokes'):
            return None
        return (len(e['strokes']), len(e['strokes'][-1]), e['strokes'][-1][-1])

    def _to_image(self, it, x, y):
        """View point -> pixel of the section image (before flip / rotation)."""
        w0, h0 = self._meta[it.sample]['dims'][it.key]
        s = self.view.frame_s
        fx, fy = (x - self.view.getWidth() / 2.0) / s, (y - ImageView.M) / s
        rh = oc.oriented_size(w0, h0, it.tags)[1]
        vx, vy = fx - it.tags.get('dx', 0), fy - (rh / 2.0 + it.tags.get('dy', 0))
        a = -math.radians(oc.norm_rot(it.tags.get('rot', 0)))
        ux = vx * math.cos(a) - vy * math.sin(a)
        uy = vx * math.sin(a) + vy * math.cos(a)
        if it.tags.get('flip_h'):
            ux = -ux
        return ux + w0 / 2.0, uy + h0 / 2.0

    def erase_begin(self, x, y):
        """Start a stroke on the current image (one undo step)."""
        self._stroke = None
        if not self.items or not self.view.frame_s:
            return
        it = self.items[self.cur]
        meta = self._meta.get(it.sample)
        if meta is None or it.key not in meta['dims']:
            return
        w0, h0 = meta['dims'][it.key]
        old = it.tags.get('erase')
        e = {'w': old['w'], 'h': old['h'], 'strokes': [list(st) for st in old['strokes']]} \
            if old else {'w': float(w0), 'h': float(h0), 'strokes': []}
        k = e['w'] / float(w0)                     # image px -> the strokes' own px
        px, py = self._to_image(it, x, y)
        st = [round(self.eraser_px() / self.view.frame_s * k, 2), round(px * k, 1), round(py * k, 1)]
        self._push()
        e['strokes'].append(st)
        it.tags['erase'] = e                       # a new dict: the undo copy keeps the old one
        self._stroke = (it, st, k)
        self._changed()

    def erase_drag(self, x, y):
        if not getattr(self, '_stroke', None):
            return
        it, st, k = self._stroke
        if it is not self.items[self.cur]:
            return
        px, py = self._to_image(it, x, y)
        px, py = round(px * k, 1), round(py * k, 1)
        if math.hypot(px - st[-2], py - st[-1]) >= max(0.5, st[0] / 6.0):
            st.extend([px, py])
            self.view.repaint()

    def erase_end(self):
        if getattr(self, '_stroke', None):
            self._stroke = None
            self.refresh()

    def erase_clear(self):
        ts = [t for t in self.targets() if oc.has_erase(t.tags)]
        if not ts:
            return
        self._push()
        for t in ts:
            t.tags.pop('erase', None)
        self._changed()

    # ---------------------------------------------------------- export preview
    def preview_image(self):
        """(BufferedImage, caption) of the current section as the export
        writes it, reduced; a text while it cannot be made yet; None when
        'Show preview' is off (then nothing is computed)."""
        if not getattr(self, 'preview_cb', None) or not self.preview_cb.isSelected() \
                or not self.items:
            return None
        it = self.items[self.cur]
        bi = self.cache_get(it.key)
        meta = self._meta.get(it.sample)
        if not bi or meta is None or it.key not in meta['dims']:
            return u"Export preview: loading..."
        w0, h0 = meta['dims'][it.key]
        common = self.pv_mode.getSelectedIndex() == 1
        if common:
            canvas = self._pv_canvas()
            if canvas is None:
                return u"Export preview: measuring the images..."
            W, H = canvas[0], canvas[1]
            tkey = (it.tags.get('rot'), it.tags.get('flip_h'), it.tags.get('dx'), it.tags.get('dy'),
                    self._erase_sig(it.tags))
        else:
            canvas = None
            W, H = oc.own_box_px(w0, h0, it.tags)
            c = it.tags.get('center') or {}
            tkey = (oc.norm_rot(it.tags.get('rot', 0)), bool(it.tags.get('flip_h')),
                    self._erase_sig(it.tags), c.get('x'), c.get('y'))      # moves unused
        k = ImageView.PV_MAX / float(max(W, H, 1))
        key = (it.key, tkey, canvas, k, self._kind(), getattr(self, '_lut_key', None),
               self.display_lut() is not None, id(bi))
        if key != self._pv_key:
            from ij import ImagePlus
            info = {}
            out = oc.preview_ip(ImagePlus("", bi).getProcessor(), (w0, h0), it.tags, k, canvas, 0,
                                info)
            pbi = out.convertToRGB().getBufferedImage()
            lut = self.display_lut()
            if lut is not None:
                LookupOp(lut, None).filter(pbi, pbi)
            box = info.get('box')
            if box:                                  # cropped to what erasing left
                W, H = oc.own_box_px(w0, h0, it.tags, box)
            cap = u"Export preview: %s, %s%d x %d px" % (
                "same size for all" if common else "own box", "about " if box else "", W, H)
            self._pv_key, self._pv = key, (pbi, cap)
        return self._pv

    def _pv_canvas(self):
        """The export's common box (all sections), from the file sizes,
        read once in the background."""
        miss = [it for it in self.items if it.key not in self._dims0]
        if not miss:
            return oc.common_canvas(self.items, size_of=lambda it: self._dims0[it.key])
        if not self._dims_busy:
            self._dims_busy = True
            win = self
            def work():
                try:
                    for it in miss:
                        try:
                            win._dims0[it.key] = oc.image_dims(it.files[0])
                        except Exception as e:
                            IJ.log("[Orienter] size of %s: %s" % (it.label, e))
                            win._dims0[it.key] = (1, 1)
                finally:
                    win._dims_busy = False
                    on_edt(win.view.repaint)
            t = threading.Thread(target=work)
            t.setDaemon(True)
            t.start()
        return None

    def move_order(self, d):
        """Move the current section one place earlier (d = -1) or later
        (+1) within its sample; the sample's numbers are handed out again
        in the new order (the export renames the files)."""
        if not self.items or self.items[self.cur].orig_nnn is None:
            return
        idx = self.sample_idx()
        k = idx.index(self.cur)
        j = k + d
        if not (0 <= j < len(idx)):
            self._flash = "already the %s section of this sample" % ("first" if d < 0 else "last")
            self.refresh()
            return
        self._push()
        a, b = idx[k], idx[j]
        self.items[a], self.items[b] = self.items[b], self.items[a]
        oc.renumber_sample([self.items[i] for i in idx])
        self.cur = b
        self.sel, self.anchor = None, None
        self._changed()

    def _changed(self):
        self.dirty = True
        self.save_lbl.setText(spp.UNSAVED_TEXT)
        self.save_lbl.setForeground(Color(200, 120, 0))
        self.refresh()

    # ---------------------------------------------------------- save / apply
    def save(self):
        try:
            if self.mode == 'project':
                self.proj = oc.save_tags_project(self.root, self.items)
                where = spp.project_path(self.root)
            else:
                oc.save_tags_folder(self.base, self.items)
                where = os.path.join(self.base, oc.TAGS_FILE)
        except Exception as e:
            IJ.log(traceback.format_exc())
            JOptionPane.showMessageDialog(self, "Save failed: %s" % e)
            return False
        self.dirty = False
        self.save_lbl.setText(spp.saved_text())
        self.save_lbl.setForeground(Color(40, 120, 60))
        IJ.log("[Orienter] saved to " + where)
        return True

    def open_apply(self):
        nv = sum(1 for it in self.items if not it.validated)
        if nv and JOptionPane.showConfirmDialog(
                self, "%d of %d section(s) are not validated yet. Continue?" % (nv, len(self.items)),
                "Export files", JOptionPane.OK_CANCEL_OPTION) != JOptionPane.OK_OPTION:
            return
        groups = sorted(oc.item_groups(self.items, self.base))
        # in place only for section folders (never a project root or a plain image folder)
        root = getattr(self, 'root', None)
        root = os.path.abspath(root).lower() if root else None
        can_inplace = all(os.path.exists(os.path.join(b, "sections.csv")) and
                          b.lower() != root for b in groups)
        dlg = JDialog(self, "Export oriented files", False)
        c = dlg.getContentPane()
        c.setLayout(BorderLayout())
        new_cb = JCheckBox("Write all files to a new folder (section files kept)", True)
        new_cb.setEnabled(can_inplace)
        same_cb = JCheckBox("Same size for all images (one box around every image, keeps the moves)", False)
        pyr_cb = JCheckBox("Save as pyramidal OME-TIFF", False)
        pyr_cb.setToolTipText("<html>TIF files are written as .ome.tif with a resolution pyramid "
                              "(SubIFDs, 2x smaller per level),<br>512 x 512 tiles and zlib "
                              "(lossless) compression, pixel size in the metadata.<br>"
                              "Bio-Formats (Fiji, ABBA, QuPath) opens them directly. "
                              "JPG / PNG files are written as before.<br>"
                              "Needs 'Write all files to a new folder'.</html>")
        cap = oc.auto_workers_cap()
        w_opts = [u"Automatic (up to %d on this computer)" % cap] + [
            (u"1 (one at a time)" if n == 1 else u"%d" % n) for n in range(1, oc.MAX_WORKERS + 1)]
        workers_box = JComboBox(w_opts)
        w0 = int(Prefs.get(PREF_WORKERS, 0))
        workers_box.setSelectedIndex(w0 if 0 <= w0 <= oc.MAX_WORKERS else 0)
        workers_note = JLabel(" ")
        def workers_changed(e=None):
            n = workers_box.getSelectedIndex()
            Prefs.set(PREF_WORKERS, n)
            if n == 0:
                workers_note.setText(
                    u"<html>Automatic: up to %d here (cores minus two, at most %d), and fewer "
                    u"when Fiji is short of memory for the largest image.<br>The files of one "
                    u"section are written one after the other. The Log gives the number "
                    u"used.</html>" % (cap, oc.MAX_WORKERS))
            elif n < cap:
                workers_note.setText(WORKERS_SLOWER)
            elif n > cap:
                workers_note.setText(WORKERS_MORE)
            else:
                workers_note.setText(u"<html>The same as automatic on this computer "
                                     u"(memory is still checked).</html>")
            dlg.pack()
        workers_box.addActionListener(_Act(workers_changed))
        dest = JLabel(" ")
        info = JLabel(" ")
        info.setForeground(Color(200, 60, 60))
        def refresh(e=None):
            outs = u", ".join(os.path.basename(oc.oriented_dir(b)) for b in groups)
            if new_cb.isSelected():
                dest.setText(u"<html>New folder beside the section folder: %s<br>"
                             u"every image is written (re-oriented or copied)</html>" % outs)
            else:
                dest.setText(u"<html>The section folder is renamed to %s and only the "
                             u"re-oriented images are rewritten.<br>Unturned images: "
                             u"export again from step 2.</html>" % outs)
            # in place, unturned files stay plain TIF: pyramids need a new folder
            pyr_cb.setEnabled(new_cb.isSelected())
            if not new_cb.isSelected():
                pyr_cb.setSelected(False)
            info.setText(" ")
        new_cb.addActionListener(_Act(refresh))
        refresh()
        body = JPanel()
        body.setLayout(BoxLayout(body, BoxLayout.Y_AXIS))
        body.setBorder(BorderFactory.createEmptyBorder(4, 8, 4, 8))
        r2 = JPanel(FlowLayout(FlowLayout.LEFT)); r2.add(new_cb)
        r2d = JPanel(FlowLayout(FlowLayout.LEFT)); r2d.add(dest)
        body.add(cex._tgroup("Destination", r2, r2d))
        r1 = JPanel(FlowLayout(FlowLayout.LEFT)); r1.add(same_cb)
        r1d = JPanel(FlowLayout(FlowLayout.LEFT))
        r1d.add(JLabel("Off: each image flipped / rotated in its own bounding box (moves not used)"))
        body.add(cex._tgroup("Size", r1, r1d))
        r4 = JPanel(FlowLayout(FlowLayout.LEFT)); r4.add(pyr_cb)
        r4d = JPanel(FlowLayout(FlowLayout.LEFT))
        r4d.add(JLabel("<html>On: TIF files become .ome.tif (pyramid, 512 px tiles, lossless) "
                       "for ABBA / QuPath.<br>Off: TIF as before. The pixel size is written "
                       "either way.</html>"))
        body.add(cex._tgroup("Format", r4, r4d))
        r5 = JPanel(FlowLayout(FlowLayout.LEFT))
        r5.add(JLabel("Sections at once:")); r5.add(workers_box)
        r5d = JPanel(FlowLayout(FlowLayout.LEFT)); r5d.add(workers_note)
        body.add(cex._tgroup("Speed", r5, r5d))
        c.add(body, BorderLayout.CENTER)
        def plan():
            new = new_cb.isSelected()
            if not new:
                taken = [oc.oriented_dir(b) for b in groups if os.path.exists(oc.oriented_dir(b))]
                if taken:
                    info.setText(u"%s already exists: rename or delete it first"
                                 % os.path.basename(taken[0]))
                    return None, None
            try:
                return new, oc.plan_apply(self.items, self.base, new, same_cb.isSelected(),
                                          pyr_cb.isSelected(), self._um_for())
            except ValueError as e:          # moved sections: in place, or name without its number
                info.setText(u"%s" % e)
                return None, None
        def preview():
            new, jobs = plan()
            if jobs is not None:
                self._job_table(jobs, new, dlg)
        def run():
            new, jobs = plan()
            if jobs is not None:
                dlg.dispose()
                self._run_apply(jobs, new)
        r3 = JPanel(FlowLayout(FlowLayout.RIGHT))
        r3.add(_btn("Preview job list", preview)); r3.add(_btn("Export", run))
        r3.add(_btn("Close", dlg.dispose))
        south = JPanel(BorderLayout())
        south.setBorder(BorderFactory.createEmptyBorder(0, 12, 6, 6))
        south.add(info, BorderLayout.CENTER)
        south.add(r3, BorderLayout.EAST)
        c.add(south, BorderLayout.SOUTH)
        workers_changed()
        dlg.setLocationRelativeTo(self)
        dlg.setVisible(True)

    def _um_for(self):
        """item -> pixel size in um, for files that carry none: the project
        setting, else the slide's own image metadata (as step 2 uses it).
        None outside project mode."""
        proj, root = self.proj, getattr(self, 'root', None)
        if not proj or not root:
            return None
        set_um = proj.get('settings', {}).get('pixel_size_um')
        cache = {}

        def f(it):
            if set_um:
                return float(set_um)
            sec = proj.get('sections', {}).get(it.key)
            if not sec:
                return None
            sid = sec.get('slide')
            if sid not in cache:
                um = None
                chs = proj.get('slides', {}).get(sid, {}).get('channels') or {}
                for _ch, rel in sorted(chs.items()):
                    um = cex.core.file_um_per_px(spp.abs_path(root, rel))
                    if um:
                        break
                cache[sid] = um
            return cache[sid]
        return f

    def _job_table(self, jobs, new, parent):
        cols = ['label', 'action', 'tags', 'file', 'status']
        model = cex._ROModel(cols, 0)
        for j in jobs:
            model.addRow([j[k] for k in cols])
        t = JTable(model)
        t.setAutoCreateRowSorter(True)
        for i, w in enumerate([140, 70, 80, 520, 130]):
            t.getColumnModel().getColumn(i).setPreferredWidth(w)
        d = JDialog(parent, "Job list - %d file(s)" % len(jobs), False)
        d.setSize(1000, 600)
        d.setLocationRelativeTo(parent)
        d.getContentPane().add(JScrollPane(t), BorderLayout.CENTER)
        nt = sum(1 for j in jobs if j['action'] != 'copy')
        bottom = JPanel(BorderLayout())
        bottom.add(JLabel("  transform %d   copy %d   overwrite %d" % (
            nt, len(jobs) - nt, sum(1 for j in jobs if j['status'] != 'ok'))), BorderLayout.CENTER)
        def save_csv():
            ch = JFileChooser(self.base)
            if ch.showSaveDialog(d) == JFileChooser.APPROVE_OPTION:
                cex.write_csv(ch.getSelectedFile().getAbsolutePath(), jobs, cols)
        row = JPanel(FlowLayout(FlowLayout.RIGHT))
        row.add(_btn("Save CSV...", save_csv))
        row.add(_btn("Apply these", lambda: (d.dispose(), parent.dispose(), self._run_apply(jobs, new))))
        row.add(_btn("Close", d.dispose))
        bottom.add(row, BorderLayout.EAST)
        d.getContentPane().add(bottom, BorderLayout.SOUTH)
        d.setVisible(True)

    def _run_apply(self, jobs, new):
        groups = oc.item_groups(self.items, self.base)
        outs = [oc.oriented_dir(b) for b in sorted(groups)]
        # ask only when something existing is replaced or renamed
        msg = None
        if new:
            nover = sum(1 for j in jobs if j['status'] != 'ok')
            if nover:
                msg = u"%d existing file(s) in\n%s\nwill be overwritten." % (nover, u"\n".join(outs))
        else:
            msg = u"Rename\n%s\nand rewrite %d re-oriented file(s) there?" % (
                u"\n".join(u"%s -> %s" % (os.path.basename(b), os.path.basename(oc.oriented_dir(b)))
                           for b in sorted(groups)), len(jobs))
        if msg and JOptionPane.showConfirmDialog(self, msg, "Apply",
                                                 JOptionPane.OK_CANCEL_OPTION) != JOptionPane.OK_OPTION:
            return
        if not self.save():
            return
        if not new:
            try:
                oc.rename_for_apply(self.items, self.base)
            except Exception as e:
                JOptionPane.showMessageDialog(self, u"Could not rename the section folder "
                                              u"(a file in it may be open):\n%s" % e,
                                              "Apply", JOptionPane.ERROR_MESSAGE)
                return
        fill = float((self.proj or {}).get('settings', {}).get('fill_value', 0) or 0)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        prog = cex.ProgressDialog(self, "Applying orientation", len(jobs))
        win = self
        def work():
            t0 = time.time()
            want = int(Prefs.get(PREF_WORKERS, 0))
            done, errors = oc.run_apply(jobs, fill, prog, log=IJ.log,
                                        want=want if 0 < want <= oc.MAX_WORKERS else None)
            cancelled = prog.cancelled
            try:
                for b in sorted(groups):
                    out = oc.oriented_dir(b)
                    js = [j for j in jobs if j['group'] == b]
                    oc.write_apply_records(out, groups[b], js, sum(1 for j in js if j.get('done')),
                                           errors, stamp, b, cancelled, in_place=not new)
                    if win.mode == 'project':
                        rec = {'stamp': stamp, 'stage': 3, 'folder': spp.rel_path(win.root, out),
                               'source': spp.rel_path(win.root, b), 'files': done,
                               'cancelled': cancelled, 'in_place': not new}
                        spp.update_project(win.root,
                                           lambda p, rec=rec: p.setdefault('exports', []).append(rec))
            except Exception as e:
                errors.append("records: %s" % e)
                IJ.log(traceback.format_exc())
            def fin():
                prog.dispose()
                JOptionPane.showMessageDialog(win, u"%s: %d file(s) in %.0f s%s\n%s%s" % (
                    "Cancelled" if cancelled else "Done", done, time.time() - t0,
                    ("\n%d error(s), see Log" % len(errors)) if errors else "", u"\n".join(outs),
                    u"" if new else u"\n\nThe section folder was renamed: the Orienter "
                                    u"closes (open the oriented folder again if needed)."))
                for e in errors[:50]:
                    IJ.log("[Orienter] " + e)
                if not new:            # its items still point at the old folder
                    win.dirty = False
                    win.dispose()
            on_edt(fin)
        t = threading.Thread(target=work)
        t.setDaemon(True)
        t.start()
        prog.setVisible(True)

    def _close(self):
        if self.dirty:
            r = JOptionPane.showConfirmDialog(self, "Save orientation / validation before closing?",
                                              "Unsaved changes", JOptionPane.YES_NO_CANCEL_OPTION)
            if r in (JOptionPane.CANCEL_OPTION, JOptionPane.CLOSED_OPTION):
                return
            if r == JOptionPane.YES_OPTION and not self.save():
                return
        self._alive = False
        with self._lock:
            self._lock.notifyAll()
        self.dispose()
