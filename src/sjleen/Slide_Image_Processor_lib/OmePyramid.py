# ============================================================
# OmePyramid.py  (fork: pyramidal OME-TIFF output)
#
# write_pyramid(imp, path): one ImagePlus -> one .ome.tif with a
# resolution pyramid in SubIFDs (Bio-Formats PyramidOMETiffWriter),
# each level 2x smaller than the one above, 512 x 512 tiles, lossless
# compression. Bio-Formats (Fiji, ABBA, QuPath) opens it directly.
#
# Kept in the metadata: channel names and colors (from the LUTs) and
# the pixel size in um (from the image calibration).
# ============================================================

import os

from ij.process import ImageProcessor

OME_EXT     = ".ome.tif"
TILE        = 512
COMPRESSION = "zlib"          # lossless (deflate); Bio-Formats reads it everywhere
UM = unichr(181) + u"m"       # micro sign + m, as ImageJ shows it
# length units -> um (ImageJ spells um several ways)
_UNIT_UM = {u'micron': 1.0, u'microns': 1.0, u'um': 1.0, UM: 1.0,
            unichr(956) + u"m": 1.0, u'nm': 0.001, u'mm': 1000.0, u'cm': 10000.0,
            u'm': 1e6}


def is_ome(path):
    p = path.lower()
    return p.endswith(OME_EXT) or p.endswith(".ome.tiff")


def ome_name(path):
    """'x.tif' -> 'x.ome.tif' (an .ome.tif stays as it is)."""
    if is_ome(path):
        return path
    return os.path.splitext(path)[0] + OME_EXT


def um_per_px(imp):
    """Pixel width in um from the image calibration, or None."""
    cal = imp.getCalibration()
    k = _UNIT_UM.get((cal.getUnit() or u"").strip().lower())
    if not k or not cal.scaled() or cal.pixelWidth <= 0:
        return None
    return cal.pixelWidth * k


def tif_um(path):
    """Pixel width in um stored in a TIF, read from its header only (no
    pixels), or None. ImageJ keeps the unit in the description
    ('unit=micron' or 'unit=\\u00B5m'), not in the TIFF unit tag."""
    try:
        from ij.io import TiffDecoder
        fi = TiffDecoder(os.path.dirname(path) + os.sep,
                         os.path.basename(path)).getTiffInfo()[0]
        unit = None
        for line in (fi.description or u"").split(u"\n"):
            if line.startswith(u"unit="):
                unit = line[5:]
        if unit is None:
            unit = fi.unit or u""
        unit = unit.replace(u"\\u00B5", UM[0]).replace(u"\\u00b5", UM[0]).strip().lower()
        k = _UNIT_UM.get(unit)
        if k and fi.pixelWidth > 0 and fi.pixelWidth != 1.0:
            return fi.pixelWidth * k
    except Exception:
        pass
    return None


def channel_names(path):
    """Channel names stored in an OME-TIFF ([] if none)."""
    from loci.formats import ImageReader, MetadataTools
    r = ImageReader()
    m = MetadataTools.createOMEXMLMetadata()
    r.setMetadataStore(m)
    try:
        r.setId(path)
        return [m.getChannelName(0, c) for c in range(m.getChannelCount(0))]
    except Exception:
        return []
    finally:
        r.close()


def set_um_per_px(imp, um):
    """Calibrate imp: square pixels of um micrometres."""
    cal = imp.getCalibration()
    cal.pixelWidth = cal.pixelHeight = float(um)
    cal.setUnit(UM)


def level_sizes(w, h, tile=TILE):
    """[(w, h)] of every level, full size first, halving until the
    largest side fits in one tile."""
    out = [(w, h)]
    while max(w, h) > tile and min(w, h) > 1:
        w, h = max(1, w // 2), max(1, h // 2)
        out.append((w, h))
    return out


def _plane_bytes(ip, little):
    from loci.common import DataTools
    from jarray import zeros
    bd = ip.getBitDepth()
    px = ip.getPixels()
    if bd == 8:
        return px
    if bd == 16:
        return DataTools.shortsToBytes(px, little)
    if bd == 32:
        return DataTools.floatsToBytes(px, little)
    # RGB: planar (all r, then all g, then all b). Interleaved input is
    # scrambled by the writer's tiling once the image is wider than a tile.
    from java.lang import System
    n = len(px)
    r, g, bl = zeros(n, 'b'), zeros(n, 'b'), zeros(n, 'b')
    ip.getRGB(r, g, bl)
    out = zeros(n * 3, 'b')
    System.arraycopy(r, 0, out, 0, n)
    System.arraycopy(g, 0, out, n, n)
    System.arraycopy(bl, 0, out, 2 * n, n)
    return out


def _half(ip, w, h):
    """Downsample to w x h, averaging the pixels it drops."""
    ip.setInterpolationMethod(ImageProcessor.BILINEAR)
    return ip.resize(w, h, True)


def _channel_color(imp, c):
    """(r, g, b) at the top of channel c's LUT (c from 1), or None."""
    try:
        if imp.isComposite():
            lut = imp.getChannelLut(c)
        else:
            lut = imp.getProcessor().getLut()
        if lut is None:
            return None
        rgb = lut.getRGB(255)
        return ((rgb >> 16) & 0xff, (rgb >> 8) & 0xff, rgb & 0xff)
    except Exception:
        return None


def write_pyramid(imp, path, tile=TILE, compression=COMPRESSION):
    """Write imp (any C / Z / T; 8, 16, 32-bit or RGB) as a pyramidal
    OME-TIFF at path. Returns the number of resolution levels."""
    from loci.formats import MetadataTools
    from loci.formats.out import PyramidOMETiffWriter
    from loci.common.services import ServiceFactory
    from loci.formats.services import OMEXMLService
    from ome.xml.model.primitives import PositiveInteger, Color as OmeColor
    from ome.units.quantity import Length
    from ome.units import UNITS

    w, h = imp.getWidth(), imp.getHeight()
    nc, nz, nt = imp.getNChannels(), imp.getNSlices(), imp.getNFrames()
    stack = imp.getStack()
    if nc * nz * nt != stack.getSize():         # plain stack: treat as Z
        nc, nz, nt = 1, stack.getSize(), 1
    bd = imp.getBitDepth()
    rgb = bd == 24
    ptype = {8: "uint8", 16: "uint16", 32: "float", 24: "uint8"}[bd]
    little = True
    spp_ = 3 if rgb else 1
    sizes = level_sizes(w, h, tile)

    service = ServiceFactory().getInstance(OMEXMLService)
    meta = service.createOMEXMLMetadata()
    MetadataTools.populateMetadata(meta, 0, imp.getTitle(), little, "XYCZT", ptype,
                                   w, h, nz, nc * spp_, nt, spp_)
    for c in range(nc):
        label = stack.getSliceLabel(c + 1)       # channel name (step-2 hyperstacks)
        if label and nz * nt == 1:
            meta.setChannelName(label.split("\n")[0], 0, c)
        col = None if rgb else _channel_color(imp, c + 1)
        if col:
            meta.setChannelColor(OmeColor(col[0], col[1], col[2], 255), 0, c)
    um = um_per_px(imp)
    if um:
        meta.setPixelsPhysicalSizeX(Length(um, UNITS.MICROMETER), 0)
        meta.setPixelsPhysicalSizeY(Length(um, UNITS.MICROMETER), 0)
    for r in range(1, len(sizes)):
        meta.setResolutionSizeX(PositiveInteger(sizes[r][0]), 0, r)
        meta.setResolutionSizeY(PositiveInteger(sizes[r][1]), 0, r)

    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        try:
            os.makedirs(d)
        except OSError:              # another export thread made it first
            if not os.path.isdir(d):
                raise
    if os.path.exists(path):                     # the writer would append to it
        os.remove(path)
    est = w * h * stack.getSize() * (3 if rgb else bd // 8) * 4 // 3
    writer = PyramidOMETiffWriter()
    writer.setMetadataRetrieve(meta)
    writer.setBigTiff(est > 3500 * 1024 * 1024)
    writer.setCompression(compression)
    writer.setInterleaved(False)
    writer.setWriteSequentially(True)
    writer.setTileSizeX(tile)
    writer.setTileSizeY(tile)
    writer.setId(path)
    try:
        planes = [stack.getProcessor(i) for i in range(1, stack.getSize() + 1)]
        for r, (lw, lh) in enumerate(sizes):
            writer.setResolution(r)
            if r:
                planes = [_half(ip, lw, lh) for ip in planes]
            for i, ip in enumerate(planes):
                writer.saveBytes(i, _plane_bytes(ip, little))
    finally:
        writer.close()
    return len(sizes)
