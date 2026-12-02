#!/usr/bin/env python3
"""Shrink a PDF the unusual way: usage squeeze.py in.pdf out.pdf [--ppi 150] [--slack 0.03]   (no arguments: show the defaults)
Enjoying PdfPiston? You can buy me a coffee, thank you! https://ko-fi.com/guillermovidal

Steps, in order:
 1. dedupe        byte-identical streams (fonts, images, page content) are merged into one; references are re-pointed
 2. fonts         embedded TrueType subsets lose hinting and unused tables (glyph IDs and character maps must stay identical)
 3. shared content  text blocks repeated across pages become shared form XObjects (parsed on all cores)
 4. 1-bit images  masks and bitmaps are re-encoded losslessly as CCITT Group 4
 5. photos, biggest first: cut to --ppi (pixels per printed inch), then every size (1x .. 1/8, the viewer smooths it back up
    with /Interpolate) x codec (progressive JPEG 4:2:0 at falling quality, small-palette Flate) is tried, stopping each chain
    at its first failure; the smallest result that stays within --slack SSIM of a safe q80 JPEG of the same image AND doesn't
    turn colours wrong wins. Whole images run in parallel, one per core. CMYK becomes RGB.
 6. save with Flate level 9, then re-encode the Flate streams with a better deflate encoder (7-Zip if found, else zopfli): ~8% smaller, still plain Flate.
Images are handled one at a time and in bands of rows, so RAM stays small even for huge files."""
import argparse, hashlib, io, logging, math, multiprocessing, os, re, shutil, struct, subprocess, sys, threading, time, warnings, zlib
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
import numpy as np, pikepdf
from PIL import Image
from pikepdf import Name, PdfImage
try: import resource  # Unix only: peak RAM report
except ImportError: resource = None
try: from zopfli.zlib import compress as _zopfli  # pure-pip deflate optimizer: the self-contained stand-in for 7-Zip
except ImportError: _zopfli = None

def mul(m, n):
    """Matrix product m x n in PDF row-vector convention (apply m first)."""
    a, b, c, d, e, f = m; A, B, C, D, E, F = n
    return (a*A + b*C, a*B + b*D, c*A + d*C, c*B + d*D, e*A + f*C + E, e*B + f*D + F)

MIN_PX, MIN_BYTES, MIN_G4 = 10_000, 3_000, 60  # smaller images can't repay the encoder search / the G4 re-encode
BAND = 256  # rows processed at a time by the color conversion and the quality check (bounds temporary RAM)

# RGB of the 16 CMYK corners (poppler's DeviceCMYK table), index = c*8+m*4+y*2+k
CORNERS = np.array([[1,1,1],[.1373,.1216,.1255],[1,.949,0],[.1098,.102,0],[.9255,0,.549],[.1412,0,0],[.9294,.1098,.1412],[.1333,0,0],
                    [0,.6784,.9373],[0,.0588,.1412],[0,.651,.3137],[0,.0745,0],[.1804,.1922,.5725],[0,0,.0078],[.2118,.2119,.2235],[0,0,0]], np.float32)

def cmyk_to_rgb(img, invert):
    """Same colors a viewer shows for DeviceCMYK, unlike PIL's naive convert (which looks too saturated).
    Works BAND rows at a time: the float temporaries are ~30 bytes per pixel, too much for a whole big image."""
    src = np.asarray(img); out = np.empty(src.shape[:2] + (3,), np.uint8)
    for r in range(0, len(src), BAND):
        a = src[r:r + BAND].astype(np.float32) / 255
        if invert: a = 1 - a
        o = 0
        for i in range(16):
            w = 1
            for ch, bit in zip(range(4), (8, 4, 2, 1)):
                w = w * (a[..., ch] if i & bit else 1 - a[..., ch])
            o = o + w[..., None] * CORNERS[i]
        out[r:r + BAND] = (o * 255 + .5).astype(np.uint8)
    return Image.fromarray(out, "RGB")

SCALES = (1, .75, .5, .35, .25, .125)
DCT_Q, PAL_N = (80, 65, 50, 35), (64, 16)  # quality ladders, best first; JPEG2000 was dropped: it won 0 of 27 test images and cost ~25% of the time
IMG = [None]  # the image this process is working on (each worker handles one image at a time)

def encode(img, kind, p):
    """-> (bytes, pdf filter, decoded PIL image, palette or None), or None if this codec doesn't apply"""
    b = io.BytesIO()
    if kind == "DCT":  # progressive JPEG, 4:2:0 chroma
        img.save(b, "JPEG", quality=p, optimize=True, progressive=True, subsampling=2)
        return b.getvalue(), "DCT", Image.open(io.BytesIO(b.getvalue())), None
    if img.mode != "L":  # flat graphics: a p-color palette beats any lossy codec
        q = img.quantize(p, Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        return zlib.compress(q.tobytes(), 9), "Flate", q.convert("RGB"), bytes(q.getpalette()[:p * 3]).ljust(p * 3, b"\0")

def _f(x):
    """7x7 mean filter with mirrored edges: the same numbers as scipy.ndimage.uniform_filter(x, 7), using only numpy"""
    for _ in (0, 1):  # rows, then (on the transpose) columns
        c = np.cumsum(np.pad(x, ((3, 3), (0, 0)), mode="symmetric"), axis=0, dtype=np.float64)
        c = np.concatenate([np.zeros((1, c.shape[1])), c])
        x = ((c[7:] - c[:-7]) / 7).astype(np.float32).T
    return x

def luma(img, r0, r1):
    return np.asarray(img.crop((0, r0, img.width, r1)).convert("L"), np.float32)

def ssim(dec):
    """Quality of `dec` vs the current image after the viewer's bilinear upscale back to full size. Returns
    (SSIM on luma, % of non-background pixels whose colour is off by more than 32/255). SSIM (7x7 window) uses tiny
    stabilizing constants so dark, low-contrast detail still counts, and each band of rows is scored by its WORST 10% of
    windows, so blur or a halo in one area can't hide behind large smooth ones. SSIM can't see hue, so colour is
    measured too: a 16-colour palette scores well on luma while turning orange bars green and a blue label teal."""
    orig = IMG[0]; w, h = orig.size
    dec = dec.resize((w, h), Image.BILINEAR).convert(orig.mode)
    c1, c2 = (0.003 * 255) ** 2, (0.009 * 255) ** 2
    tails, bad, n_ink, hue_n, hue_bad = [], 0, 0, np.zeros(9), np.zeros(9)
    for r0 in range(0, h, BAND):
        r1 = min(h, r0 + BAND); p0, p1 = max(0, r0 - 3), min(h, r1 + 3)  # 3-row halo = half the window, so bands match a whole-image run
        a, b = luma(orig, p0, p1), luma(dec, p0, p1)
        ma, mb = _f(a), _f(b)
        m = (((2 * ma * mb + c1) * (2 * (_f(a * b) - ma * mb) + c2)) /
             ((ma * ma + mb * mb + c1) * (_f(a * a) - ma * ma + _f(b * b) - mb * mb + c2)))[r0 - p0:r0 - p0 + r1 - r0].ravel()
        k = max(1, m.size // 10)
        tails.append(np.partition(m, k - 1)[:k])
        ra, rb = np.asarray(orig.crop((0, r0, w, r1)), np.int16), np.asarray(dec.crop((0, r0, w, r1)), np.int16)
        diff, ink = np.abs(ra - rb), ra < 235  # "ink" = not near-white background, so big white margins don't dilute the score
        if diff.ndim == 3: diff, ink = diff.max(axis=2), ink.any(axis=2)
        bad += int(((diff > 32) & ink).sum()); n_ink += int(ink.sum())
        if ra.ndim == 3:  # strongly coloured pixels, hue by hue: a few blue markers must not hide behind a big red box
            sat = np.ptp(ra, axis=2) > 96; hue = (ra.argmax(2) * 3 + ra.argmin(2))[sat]
            hue_n += np.bincount(hue, minlength=9); hue_bad += np.bincount(hue, weights=diff[sat] > 80, minlength=9)
    worst_hue = float(np.where(hue_n >= 12, 100 * hue_bad / np.maximum(hue_n, 1), 0).max())
    return float(np.concatenate(tails).mean()), 100 * bad / max(1, n_ink), worst_hue

def baseline():
    """Worker: (SSIM, % badly-off pixels) of a safe encode (JPEG q80, full size): how good this image reasonably looks."""
    b = io.BytesIO(); IMG[0].save(b, "JPEG", quality=80, optimize=True, subsampling=2)
    return ssim(Image.open(b))

def colour_bars(base):
    """limits on (% of ink badly off, % of the worst-hit hue badly off) from the safe encode's own scores; the second is
    capped, because on thin line art even that encode smears colour"""
    return max(2 * base[1], 3.0), min(max(2 * base[2], 10.0), 40.0)

def pick(img, bar, cbar, limit):
    """Smallest encoding of `img` that is under `limit` bytes and passes both quality bars. Quality only gets worse down
    the JPEG quality ladder, down the size ladder and down the palette ladder, so each chain stops at its first failure
    instead of trying everything: on 27 real images this found the same winner as trying all 54 candidates, with 4-7
    quality checks instead of 54 (7.8x less work)."""
    best = None
    def attempt(small, s, kind, p):
        nonlocal best, limit
        r = encode(small, kind, p)
        if not r: return False
        sc, ce, se = ssim(r[2])
        ok = sc >= bar and ce <= cbar[0] and se <= cbar[1]
        if ok and len(r[0]) < limit:
            best, limit = (len(r[0]), r[0], r[1], small.size, small.mode, r[3], s != 1), len(r[0])
        return ok
    for kind, ladder in (("DCT", DCT_Q), ("PAL", PAL_N)):
        for s in SCALES:
            small = img if s == 1 else img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.LANCZOS)
            ok = False
            for p in ladder:
                if not attempt(small, s, kind, p): break
                ok = True
            if not ok: break  # even the best setting fails at this size: smaller sizes can only be worse
    return best

def _shrink(spec):
    """Worker: everything for one image: decode, the safe-JPEG yardstick, then the ordered search.
    Returns (best candidate or None, (decoded w, h, ssim bar, badly-off bar)); (None, None) if anything went wrong."""
    kind, payload, target, has_decode, orig, slack = spec
    try:
        IMG[0] = decode_jpeg(payload, has_decode, target) if kind == "jpeg" else payload
        base = baseline()
        bar, cbar = base[0] - slack, colour_bars(base)
        return pick(IMG[0], bar, cbar, orig), (IMG[0].width, IMG[0].height, bar, cbar[0])
    except Exception: return None, None

def placements(pdf):
    """objgen -> largest (width, height) in points that any draw of that image occupies on a page"""
    out = {}
    def walk(obj, ctm, depth=0):
        xo = obj.get("/Resources", {}).get("/XObject", {})
        stack = []
        for operands, op in pikepdf.parse_content_stream(obj):
            o = str(op)
            if o == "q": stack.append(ctm)
            elif o == "Q" and stack: ctm = stack.pop()
            elif o == "cm": ctm = mul(tuple(map(float, operands)), ctm)
            elif o == "Do" and str(operands[0]) in xo:
                x = xo[str(operands[0])]
                if x.get("/Subtype") == "/Image":
                    w, h = math.hypot(ctm[0], ctm[1]), math.hypot(ctm[2], ctm[3])
                    pw, ph = out.get(x.objgen, (0, 0)); out[x.objgen] = (max(pw, w), max(ph, h))
                elif x.get("/Subtype") == "/Form" and depth < 8:
                    walk(x, mul(tuple(map(float, x.get("/Matrix", [1, 0, 0, 1, 0, 0]))), ctm), depth + 1)
    for p in pdf.pages: walk(p, (1, 0, 0, 1, 0, 0))
    return out

def printed_ppi(w, h, placed):
    """pixels per inch the image really has at its printed size, or None if it is never drawn"""
    return max(w / (placed[0] / 72), h / (placed[1] / 72)) if placed and placed[0] > 0 and placed[1] > 0 else None

def finish(img, target, invert):
    """cut a decoded image down to `target` and give it RGB (or L) pixels; CMYK goes through the viewer's colour table"""
    if img.size != target: img = img.resize(target, Image.LANCZOS)
    if img.mode == "CMYK": return cmyk_to_rgb(img, invert)
    return img.convert("L" if img.mode in ("L", "1") else "RGB")

def decode_jpeg(raw, has_decode, target):
    """JPEG bytes -> image at `target`. JPEG decoders can decode at 1/2, 1/4, 1/8 size directly: far less RAM and time.
    Adobe-marked CMYK JPEGs are stored inverted; a /Decode [1 0 ..] array also inverts. One of the two -> invert."""
    img = Image.open(io.BytesIO(raw)); adobe = "adobe" in img.info
    img.draft(None, target)
    return finish(img, target, has_decode != adobe)

def load(obj, target):
    """Image XObject -> RGB/L PIL image already cut down to `target` (w, h); None if we leave it alone."""
    if obj.get("/ImageMask") or "/Mask" in obj: return None  # stencils/color-key masks
    if obj.get("/Filter") == Name.DCTDecode: return decode_jpeg(obj.read_raw_bytes(), "/Decode" in obj, target)
    return finish(PdfImage(obj).as_pil_image(), target, "/Decode" in obj)

def apply(obj, best):
    _, data, filt, (w, h), mode, pal, scaled = best
    for k in ("/DecodeParms", "/Decode", "/SMaskInData", "/BitsPerComponent"): obj.__delitem__(k) if k in obj else None
    obj.Width, obj.Height = w, h
    obj.ColorSpace = (pikepdf.Array([Name.Indexed, Name.DeviceRGB, len(pal) // 3 - 1, pikepdf.String(pal)]) if pal
                      else Name.DeviceGray if mode == "L" else Name.DeviceRGB)
    obj.BitsPerComponent = 8
    obj.Interpolate = scaled  # tell the viewer to smooth the low-res image back up
    obj.write(data, filter=Name(f"/{filt}Decode"))

def to_g4(o):
    """Lossless: re-encode a 1-bit image as CCITT Group 4 (pixel-identical, usually 2-3x smaller than Flate).
    Returns the bytes saved, 0 if it wasn't smaller. BlackIs1=True because Pillow's G4 strip is the inverse polarity
    of PDF's default (checked by rendering both in poppler)."""
    w, h, old = int(o.Width), int(o.Height), len(o.read_raw_bytes())
    b = io.BytesIO(); Image.frombytes("1", (w, h), o.read_bytes()).save(b, "TIFF", compression="group4")
    d = b.getvalue(); tags = Image.open(io.BytesIO(d)).tag_v2
    off, n = tags[273], tags[279]  # strip offsets / byte counts: the raw G4 data PDF's CCITTFaxDecode wants
    if len(off) != 1 or n[0] >= old: return 0
    o.write(d[off[0]:off[0] + n[0]], filter=Name.CCITTFaxDecode,
            decode_parms=pikepdf.Dictionary(K=-1, Columns=w, Rows=h, BlackIs1=True))
    return old - n[0]

REF_RE = re.compile(r"(\d+) (\d+) R")

def dedupe(pdf, P=None):
    """Merge byte-identical streams (fonts, images, page content...): keep one, point every reference at it; qpdf drops
    the orphans on save. Two streams only match if their dictionaries match too, with references compared through their
    already-merged targets, so identical images whose soft masks were duplicates merge in a later round.
    Returns ({removed objgen: kept objgen}, bytes freed)."""
    upd = P.update if P else (lambda *a: None)
    objs, streams = pdf.objects, []
    for i, o in enumerate(objs):
        if i % 2048 == 0: upd(i / len(objs) / 2, f"hashing streams {i}/{len(objs)}")
        if isinstance(o, pikepdf.Stream) and o.get("/Type") not in ("/XRef", "/ObjStm"):
            raw = o.read_raw_bytes()
            streams.append((o.objgen, len(raw), hashlib.md5(raw).digest(), o.stream_dict.unparse().decode("latin1")))
    canon = {}
    def target(m):
        c = canon.get((int(m[1]), int(m[2])), (int(m[1]), int(m[2]))); return f"{c[0]} {c[1]} R"
    for _ in range(6):  # a reference can only be compared once what it points to has been merged
        first, merged = {}, False
        for og, n, h, text in streams:
            if og in canon: continue
            key = (h, REF_RE.sub(target, text))
            if key in first: canon[og] = first[key]; merged = True
            else: first[key] = og
        if not merged: break
    for og in canon:
        while canon[og] in canon: canon[og] = canon[canon[og]]  # a kept copy may itself have been merged later
    freed = sum(n for og, n, _, _ in streams if og in canon)
    if canon:
        keep = {og: pdf.get_object(c) for og, c in canon.items()}
        def fix(c):  # swap references to removed copies for the kept one, inside this container and its direct children
            for k, v in list(enumerate(c) if isinstance(c, pikepdf.Array) else c.items()):
                if not isinstance(v, pikepdf.Object): continue  # ints, bools...
                if v.is_indirect:
                    if v.objgen in keep: c[k] = keep[v.objgen]
                elif isinstance(v, (pikepdf.Dictionary, pikepdf.Array)): fix(v)
        for i, o in enumerate(objs):
            if i % 2048 == 0: upd(0.5 + i / len(objs) / 2, f"pointing references at the kept copies {i}/{len(objs)}")
            if isinstance(o, (pikepdf.Stream, pikepdf.Dictionary, pikepdf.Array)): fix(o)
    upd(1.0, "done")
    return canon, freed

SHARE_OPS = set("q Q BT ET Tf Tm Td TD T* Tj TJ ' \" Tc Tw Tz TL Tr Ts cs CS sc scn SC SCN g G rg RG k K gs w J j M d ri i re f f* "
                "S s B b B* b* n W W* m l c v y h cm Do sh".split())  # operators whose effects stay inside a q..Q block
RES_OP = {"Tf": "/Font", "gs": "/ExtGState", "Do": "/XObject", "sh": "/Shading"}
DEVICE_CS = {"/DeviceGray", "/DeviceRGB", "/DeviceCMYK", "/Pattern"}

def merkle(o, memo, depth=0):
    """content hash of a PDF object, following references: two fonts/colour spaces/... that are equal in content get
    equal hashes even when they are different objects (as in a PDF merged from many files)"""
    if not isinstance(o, pikepdf.Object): return str(o)
    if o.is_indirect and o.objgen in memo: return memo[o.objgen]
    if o.is_indirect: memo[o.objgen] = "cycle"
    if depth > 12: r = "deep"
    elif isinstance(o, pikepdf.Stream):
        r = hashlib.md5(o.read_raw_bytes()).hexdigest() + "{" + ",".join(f"{k}={merkle(v, memo, depth + 1)}" for k, v in sorted(o.stream_dict.items()) if k not in ("/Length", "/Parent")) + "}"
    elif isinstance(o, pikepdf.Dictionary):
        r = "{" + ",".join(f"{k}={merkle(v, memo, depth + 1)}" for k, v in sorted(o.items()) if k != "/Parent") + "}"
    elif isinstance(o, pikepdf.Array): r = "[" + ",".join(merkle(v, memo, depth + 1) for v in o) + "]"
    else: r = str(o)
    r = hashlib.md5(r.encode()).hexdigest()[:12]
    if o.is_indirect: memo[o.objgen] = r
    return r

def page_resources(page):
    n = page.obj
    while n is not None:  # /Resources can be inherited from the page tree
        if "/Resources" in n: return n.Resources
        n = n.get("/Parent")
    return pikepdf.Dictionary()

def block_deps(ops, rid):
    """(category, name, content hash) of every resource a block uses, or None if one can't be resolved"""
    out = set()
    for operands, op in ops:
        o = str(op); cat = None
        if o in RES_OP: cat, name = RES_OP[o], str(operands[0])
        elif o in ("cs", "CS"):
            name = str(operands[0]); cat = None if name in DEVICE_CS else "/ColorSpace"
        elif o in ("scn", "SCN", "sc", "SC") and operands and isinstance(operands[-1], pikepdf.Name): cat, name = "/Pattern", str(operands[-1])
        if cat:
            if (cat, name) not in rid: return None
            out.add((cat, name, rid[(cat, name)]))
    return tuple(sorted(out))

def ser(ops):
    b = pikepdf.unparse_content_stream(ops)
    return b if b.endswith(b"\n") else b + b"\n"

def page_items(content, rid):
    """top-level pieces of a page's content (decoded bytes): ("loose", bytes) or ("blk", bytes, key, deps). A block is a
    balanced q..Q group using only SHARE_OPS: it neither depends on nor changes anything outside itself, so it can
    live in a form. `rid` maps (category, name) -> content hash of the resource, so equal resources compare equal."""
    scratch = pikepdf.new()  # pikepdf only parses stream objects; this in-memory PDF never touches the real file
    depth, cur = 0, []
    for operands, op in pikepdf.parse_content_stream(scratch.make_stream(content)):
        o = str(op)
        if depth == 0 and o != "q": yield ("loose", ser([(operands, op)])); continue
        cur.append((operands, op))
        if o == "q": depth += 1
        elif o == "Q":
            depth -= 1
            if depth == 0:
                data = ser(cur); d = block_deps(cur, rid) if all(str(x[1]) in SHARE_OPS for x in cur) else None
                yield ("blk", data, hashlib.md5(data + repr(d).encode()).digest()[:10], d) if d is not None else ("loose", data)
                cur = []
    if cur: yield ("loose", ser(cur))  # unbalanced q at the end: keep verbatim

def chunks_of(items, M):
    """group consecutive blocks into content-defined chunks (a block whose hash is 0 mod M ends a chunk), so two pages
    holding the same text split into the same chunks even when other lines differ: ("loose", bytes) or ("chunk", key, blocks)"""
    cur = []
    def done(): return ("chunk", hashlib.md5(b"".join(b[2] for b in cur)).digest(), cur)
    for it in items:
        if it[0] == "loose":
            if cur: yield done(); cur = []
            yield it
        else:
            cur.append(it)
            if int.from_bytes(it[2][:2], "big") % M == 0: yield done(); cur = []
    if cur: yield done()

def _count(args):
    """Worker: the chunks of one page group with their compressed size (a worker only handles bytes: never the PDF file)"""
    content, rid, M, minlen = args
    try:
        return [(p[1], len(zlib.compress(d, 6)) if len(d) >= minlen else 0)
                for p in chunks_of(page_items(content, rid), M) if p[0] == "chunk" for d in [b"".join(b[1] for b in p[2])]]
    except Exception: return None

def _rewrite(args):
    """Worker: one page group's new content as pieces (bytes, or ("F", chunk key)); plus the text of the chunks it owns"""
    content, rid, M, chosen, owned_keys = args
    try:
        out, owned = [], {}
        for p in chunks_of(page_items(content, rid), M):
            if p[0] == "loose": out.append(p[1])
            elif p[1] in chosen:
                out.append(("F", p[1]))
                if p[1] in owned_keys and p[1] not in owned:
                    owned[p[1]] = (b"".join(b[1] for b in p[2]), sorted({(c, n) for b in p[2] for c, n, _ in b[3]}))
            else: out.append(b"".join(b[1] for b in p[2]))
        return out, owned
    except Exception: return None

def share_content(pdf, P=None, M=16, minlen=1500, ex=None):  # measured on a real merged file: M=16/1500 saved the most (M=8/400: 2.3 MiB, 16/1500: 3.0, 64/6000: 2.7)
    """Page content repeated across pages (boilerplate in merged documents) becomes shared Form XObjects: Flate can't
    see repetition between pages, a shared form stores it once. The parsing runs on all cores (the pool `ex`) in two
    passes (count chunks, then rewrite pages); only this process touches the PDF. Returns (forms created, chunk uses replaced)."""
    upd = P.update if P else (lambda *a: None)
    memo, groups = {}, {}
    for i, p in enumerate(pdf.pages):  # pages with the same content streams and equal resources are rewritten once
        if i % 64 == 0: upd(i / len(pdf.pages) / 4, f"sharing repeated page content: reading pages {i}/{len(pdf.pages)}")
        c = p.get("/Contents")
        if c is None: continue
        res = page_resources(p)
        if any(k in res.get("/ColorSpace", {}) for k in ("/DefaultGray", "/DefaultRGB", "/DefaultCMYK")): continue  # forms don't inherit these
        ids = tuple(x.objgen for x in (c if isinstance(c, pikepdf.Array) else [c]))
        groups.setdefault((ids, merkle(res, memo)), []).append(p)
    glist, data = list(groups.values()), []
    for pages in glist:
        c, res = pages[0].Contents, page_resources(pages[0])
        content = b"\n".join(x.read_bytes() for x in (c if isinstance(c, pikepdf.Array) else [c]))
        rid = {(cat, n): merkle(o, memo) for cat in ("/Font", "/ExtGState", "/XObject", "/ColorSpace", "/Pattern", "/Shading") for n, o in res.get(cat, {}).items()}
        data.append((content, rid))
    own = ex is None
    if own: ex = ProcessPoolExecutor(os.cpu_count() or 1, mp_context=multiprocessing.get_context("spawn"))
    try:
        uses, comp, owner, keys = {}, {}, {}, []
        for g, r in enumerate(ex.map(_count, [(c, rid, M, minlen) for c, rid in data], chunksize=4)):  # pass 1: count chunks
            upd(0.25 + g / len(glist) / 4, f"sharing repeated page content: counting {g}/{len(glist)}")
            keys.append([k for k, _ in r or []])
            for key, c in r or []:
                uses[key] = uses.get(key, 0) + 1
                if key not in comp: comp[key] = c; owner[key] = g  # first group that has it owns the shared copy
        # shared only where the saving beats the form's own overhead (~110 B) and each call (~9 B)
        chosen = {k for k, c in comp.items() if c and (uses[k] - 1) * c - 110 - 9 * uses[k] > 0}
        tasks = [(c, rid, M, {k for k in keys[g] if k in chosen}, {k for k in keys[g] if k in chosen and owner[k] == g}) for g, (c, rid) in enumerate(data)]
        forms, replaced = {}, 0
        for g, r in enumerate(ex.map(_rewrite, tasks, chunksize=4)):  # pass 2: rewrite
            upd(0.5 + g / len(glist) / 2, f"sharing repeated page content: rewriting {g}/{len(glist)}")
            if r is None: continue
            out, owned = r; pages = glist[g]; res0 = page_resources(pages[0])
            for key, (text, deps) in owned.items():
                need = {}
                for cat, name in deps:
                    obj = res0[cat][name]
                    need.setdefault(cat, pikepdf.Dictionary())[name] = obj if obj.is_indirect else pdf.make_indirect(obj)
                forms[key] = (f"/Dup{len(forms)}", pdf.make_stream(text, Type=Name.XObject, Subtype=Name.Form, FormType=1,
                                                                  BBox=[-100000, -100000, 100000, 100000], Resources=pikepdf.Dictionary(need)))
            try:
                names = {forms[x[1]][0]: forms[x[1]][1] for x in out if isinstance(x, tuple)}
            except KeyError: continue  # a shared chunk's owner group failed: leave this page alone
            if names:
                replaced += sum(isinstance(x, tuple) for x in out)
                new = pdf.make_stream(b"".join(f"{forms[x[1]][0]} Do\n".encode() if isinstance(x, tuple) else x for x in out))
                for p in pages:
                    r_ = page_resources(p)
                    if "/XObject" not in r_: r_["/XObject"] = pikepdf.Dictionary()
                    for n, f in names.items(): r_.XObject[n] = f
                    p.Contents = new
    finally:
        if own: ex.shutdown()
    return len(forms), replaced

def _find_7z():
    """7-Zip on the PATH or sitting next to the program (drop 7za.exe beside PdfPiston.exe to use it)"""
    here = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    for name in ("7z", "7zz", "7za"):
        found = shutil.which(name) or shutil.which(name, path=here)
        if found: return found

SEVENZ = _find_7z()
EXTRA = bool(SEVENZ or _zopfli)  # is there an encoder for the extra-compression step?
MIN7 = 2048  # smaller streams gain next to nothing and each costs a process launch

def _sevenz_deflate(data):
    r = subprocess.run([SEVENZ, "a", "-tgzip", "-mx=9", "-mpass=5", "-mfb=128", "-si", "-so", "x.gz"], input=data, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # no console flash on Windows
    if r.returncode: return None
    gz = r.stdout; flg, i = gz[3], 10  # gzip header: skip the optional fields to reach the raw deflate data
    if flg & 4: i += 2 + int.from_bytes(gz[i:i + 2], "little")
    if flg & 8: i = gz.index(b"\0", i) + 1
    if flg & 16: i = gz.index(b"\0", i) + 1
    if flg & 2: i += 2
    return b"\x78\xda" + gz[i:-8] + struct.pack(">I", zlib.adler32(data))

def best_deflate(data):
    """Worker: a smaller deflate of `data` than zlib level 9 gives, wrapped as a zlib stream (what PDF's FlateDecode reads), or
    None. 7-Zip's encoder when it is found (fast, ~9% smaller), else zopfli (slower, ~8% smaller, ships inside the app).
    Verified by decompressing it: an unchecked result is never used."""
    try:
        z = _sevenz_deflate(data) if SEVENZ else _zopfli(data, numiterations=1) if _zopfli else None
        return z if z and zlib.decompress(z) == data else None
    except Exception: return None

def deflate_extra(path, P=None, ex=None):
    """Second pass over the SAVED file (so streams orphaned by the earlier steps are already gone): every Flate stream of
    at least MIN7 bytes is re-encoded with best_deflate. It is still plain Flate, so every viewer reads it.
    Returns (streams improved, bytes saved)."""
    upd = P.update if P else (lambda *a: None)
    tmp, n_ok, saved, own = path + ".extra.tmp", 0, 0, ex is None
    if own: ex = ProcessPoolExecutor(os.cpu_count() or 1, mp_context=multiprocessing.get_context("spawn"))
    try:
        with pikepdf.open(path) as pdf:
            cands = [o for o in pdf.objects if isinstance(o, pikepdf.Stream) and o.get("/Filter") == "/FlateDecode"
                     and o.get("/Type") not in ("/ObjStm", "/XRef") and len(o.read_raw_bytes()) >= MIN7]
            for i in range(0, len(cands), 128):  # batches bound the memory held in flight
                work = []
                for o in cands[i:i + 128]:
                    raw = o.read_raw_bytes()
                    try: work.append((o, raw, zlib.decompress(raw)))
                    except zlib.error: pass  # a damaged stream: leave it exactly as it is
                for (o, raw, _), z in zip(work, ex.map(best_deflate, [w[2] for w in work], chunksize=2)):
                    if z and len(z) < len(raw) - 16:
                        o.write(z, filter=Name.FlateDecode, decode_parms=o.get("/DecodeParms")); n_ok += 1; saved += len(raw) - len(z)
                upd(min(1.0, (i + 128) / len(cands)), f"extra compression {min(i + 128, len(cands))}/{len(cands)}  saved {mb(saved)}")
            pdf.save(tmp, compress_streams=True, recompress_flate=False, object_stream_mode=pikepdf.ObjectStreamMode.generate)  # compress what is raw (the object streams qpdf rebuilds), leave our Flate alone
    finally:
        if own: ex.shutdown()
    os.replace(tmp, path)
    return n_ok, saved

def cmaps(font):
    return {(t.platformID, t.platEncID): dict(t.cmap) for t in font["cmap"].tables}

def slim_ttf(raw):
    """TrueType subsets ship hinting programs and layout tables that PDF viewers don't need. Returns the slimmer font
    bytes, or None if anything that matters (glyph IDs, every code->glyph mapping) would change."""
    import logging
    from fontTools.ttLib import TTFont
    from fontTools import subset
    logging.getLogger("fontTools").setLevel(logging.CRITICAL)  # its warnings would scribble over the progress bar
    f = TTFont(io.BytesIO(raw)); order, maps = f.getGlyphOrder(), cmaps(f)
    o = subset.Options()
    o.hinting = False; o.legacy_cmap = True; o.glyph_names = True; o.notdef_outline = True  # keep every cmap and glyph name
    o.layout_features = []; o.name_IDs = [1, 2, 3, 4, 6]; o.name_languages = [0x409]
    o.drop_tables += ["GSUB", "GPOS", "GDEF", "kern", "gasp", "DSIG", "meta"]
    sub = subset.Subsetter(o); sub.populate(glyphs=order); sub.subset(f)
    if f.getGlyphOrder() != order or cmaps(f) != maps: return None
    b = io.BytesIO(); f.save(b); return b.getvalue()

def slim_fonts(pdf, removed, P=None):
    """Re-write every embedded TrueType (/FontFile2) stream with slim_ttf when that is clearly smaller.
    Returns (fonts slimmed, fonts seen, bytes saved)."""
    fonts = {}
    for o in pdf.objects:
        if isinstance(o, (pikepdf.Dictionary, pikepdf.Stream)):
            v = o.get("/FontFile2")
            if isinstance(v, pikepdf.Stream) and v.objgen not in removed: fonts[v.objgen] = v
    done = saved = 0
    for i, v in enumerate(fonts.values(), 1):
        if P: P.update(i / len(fonts), f"slimming embedded fonts {i}/{len(fonts)}  saved {mb(saved)}")
        try:
            new = slim_ttf(v.read_bytes())
        except Exception:  # an odd font fontTools can't handle: leave it exactly as it is
            continue
        old = len(v.read_raw_bytes()); packed = len(zlib.compress(new, 9)) if new else old
        if new and packed < old * 0.9:
            v.write(new); v.Length1 = len(new); saved += old - packed; done += 1
    return done, len(fonts), saved

def selftest():
    """3 pages, each with its own identical font stream and an identical image whose soft mask is also its own copy:
    everything should collapse to one copy each, and the pages must still reference a live image."""
    import tempfile
    pdf = pikepdf.new()
    for _ in range(3):
        pg = pdf.add_blank_page(page_size=(50, 50))
        mask = pdf.make_stream(b"\xff\x00\x00\xff", Type=Name.XObject, Subtype=Name.Image, Width=2, Height=2, ColorSpace=Name.DeviceGray, BitsPerComponent=8)
        img = pdf.make_stream(b"\x10\x20\x30\x40", Type=Name.XObject, Subtype=Name.Image, Width=2, Height=2, ColorSpace=Name.DeviceGray, BitsPerComponent=8, SMask=mask)
        font = pdf.make_stream(b"FONTDATA" * 50)
        pg.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im=img), Font=pikepdf.Dictionary(F=pikepdf.Dictionary(Type=Name.Font, FontFile=font)))
        pg.Contents = pdf.make_stream(b"q 50 0 0 50 0 0 cm /Im Do Q")  # identical on every page too
    canon, _ = dedupe(pdf)
    assert len(canon) >= 8, canon  # at least 2 copies gone from each of fonts, masks, images, page content (blank pages also leave orphan empty streams)
    path = tempfile.mktemp(suffix=".pdf"); pdf.save(path)
    back = pikepdf.open(path)
    assert len({p.Resources.XObject.Im.objgen for p in back.pages}) == 1, "pages must share one image"
    assert len({p.Resources.XObject.Im.SMask.objgen for p in back.pages}) == 1, "images must share one mask"
    assert sum(1 for o in back.objects if isinstance(o, pikepdf.Stream)) == 4, "only 4 streams may survive"
    back.close(); os.remove(path)  # Windows can't delete a file that is still open
    import subprocess
    pdf = pikepdf.new()
    for k in range(3):
        pg = pdf.add_blank_page(page_size=(300, 800))
        font = pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)  # equal content, separate object per page
        pg.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=pdf.make_indirect(font)))
        lines = [f"q BT /F1 8 Tf 1 0 0 1 10 {790 - 3.9 * j:.1f} Tm (line {j} {hashlib.md5(str(j).encode()).hexdigest()}) Tj ET Q" for j in range(200)]
        lines.insert(100, f"q BT /F1 8 Tf 1 0 0 1 200 5 Tm (unique page {k}) Tj ET Q")
        pg.Contents = pdf.make_stream("\n".join(lines).encode())
    before = [bytes(p.Contents.read_bytes()) for p in pdf.pages]
    nf, nr = share_content(pdf, None, 8, 400)  # the test pages are short: use small chunks
    assert nf >= 1 and nr >= 3, (nf, nr)
    after = [bytes(p.Contents.read_bytes()) for p in pdf.pages]
    assert all(len(a) < len(b) * 0.5 for a, b in zip(after, before)), "page content must shrink a lot"
    assert all(b"unique page" in a for a in after), "the page-specific line must stay inline"
    path = tempfile.mktemp(suffix=".pdf"); pdf.save(path)
    ref = pikepdf.new()
    for k in range(3):
        pg = ref.add_blank_page(page_size=(300, 800))
        pg.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=ref.make_indirect(pikepdf.Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))))
        pg.Contents = ref.make_stream(before[k])
    rpath = tempfile.mktemp(suffix=".pdf"); ref.save(rpath)
    if shutil.which("pdftoppm"):
        import glob
        from PIL import ImageChops
        d = tempfile.mkdtemp()
        subprocess.run(["pdftoppm", "-r", "60", "-png", path, d + "/shared"], check=True)
        subprocess.run(["pdftoppm", "-r", "60", "-png", rpath, d + "/plain"], check=True)
        for x, y in zip(sorted(glob.glob(d + "/shared*.png")), sorted(glob.glob(d + "/plain*.png"))):
            assert ImageChops.difference(Image.open(x).convert("RGB"), Image.open(y).convert("RGB")).getbbox() is None, f"{x} renders differently after sharing"
        print(f"content sharing: {nf} forms, {nr} chunk uses; page {len(before[0])} -> {len(after[0])} bytes; renders pixel-identical")
        shutil.rmtree(d)
    os.remove(path); os.remove(rpath)
    try: ttf = subprocess.run(["fc-match", "-f", "%{file}", "DejaVu Sans Mono"], capture_output=True, text=True).stdout  # Linux/macOS
    except OSError: ttf = next((p for p in (r"C:\Windows\Fonts\consola.ttf", r"C:\Windows\Fonts\arial.ttf") if os.path.exists(p)), "")  # Windows
    if ttf.endswith(".ttf"):
        from fontTools.ttLib import TTFont
        raw = open(ttf, "rb").read(); new = slim_ttf(raw)
        assert new and len(new) < len(raw), "slimming a real font must shrink it"
        a, b = TTFont(io.BytesIO(raw)), TTFont(io.BytesIO(new))
        assert a.getGlyphOrder() == b.getGlyphOrder() and cmaps(a) == cmaps(b), "glyph IDs and cmaps must be untouched"
        print(f"font slimming: {len(raw)} -> {len(new)} bytes, glyph IDs and cmaps identical")
    strip = lambda t: re.sub(r"\x1b\[[0-9;]*m", "", t)
    for f in (0.0, 0.25, 0.5, 1.0, None):
        plain = strip(Progress.bar(f, 0.3, 20)); assert len(plain) == 21 and plain[0] in "◐◑◒◓", plain
    assert strip(Progress.bar(0.0, 0, 20)) == "◐┥" + "█" * 19 and strip(Progress.bar(1.0, 0, 20)) == "◐" + "━" * 19 + "┥", "piston starts on the file and ends fully extended"
    assert "\033[31m" in Progress.bar(0.5, 0, 20), "the file is red"
    pr = Progress(); assert sum(w for _, _, w in Progress.STEPS) == 100 and pr.overall() == 0
    pr._warn("/SMask has a /Matte entry"); pr._warn("/SMask has a /Matte entry"); assert pr.history.count("warning: /SMask has a /Matte entry") == 1, "a warning is kept once"
    pr.step("images"); pr.update(0.4, "12/30 images  saved 1.2 MB"); pr.detail("obj 5 details")
    quiet = pr._lines(100, 30, 1.0); assert len(quiet) == 2 and quiet[0].index("shrink images") > quiet[0].index("]") and "┥" in quiet[1] and "MB" not in " ".join(quiet), quiet  # step bar on top, piston under it, nothing technical
    pr.debug = True; loud = pr._lines(100, 30, 1.0)
    assert "12/30 images" in loud[0] and any("steps:" in l for l in loud) and any("obj 5 details" in l for l in loud), loud
    pr = Progress()
    pr.step("fonts"); pr.update(0.5, "x"); assert abs(pr.overall() - 0.125) < 1e-9, pr.overall()  # dedupe 10 + half of fonts (5)
    pr.step("images"); pr.update(None, ""); assert abs(pr.overall() - 0.38) < 1e-9  # unknown fraction counts as 0; every earlier step counts as done (10+5+15+5+3)
    assert len(Progress.step_bar(0.4, 0, 20)) == 22 and len(Progress.step_bar(None, 0.7, 20)) == 22
    import numpy as np
    xs = np.linspace(0, 255, 300, dtype=np.float32)
    IMG[0] = Image.fromarray(np.stack([np.tile(xs, (200, 1)), np.tile(xs[:200, None], (1, 300)), np.full((200, 300), 90, np.float32)], axis=2).astype(np.uint8), "RGB")
    base = baseline(); bs, bc = base[0], colour_bars(base); best = pick(IMG[0], bs - 0.03, bc, 10 ** 9)
    assert best and best[2] in ("DCT", "Flate") and best[0] < 10 ** 9, "the search must find something for a plain gradient"
    assert pick(IMG[0], bs - 0.03, bc, 10) is None, "nothing may be returned when no encoding is under the size limit"
    spec = _shrink(("pil", IMG[0], IMG[0].size, False, 10 ** 9, 0.03))
    assert spec[0] and spec[1][0] == 300, "the worker entry point must return a candidate and the decoded size"
    art = np.full((66, 996, 3), 255, np.uint8); art[10:14] = art[50:54] = 150
    for x in range(100, 900, 200): art[48:55, x:x + 5] = (0, 128, 255)
    spec = _shrink(("pil", Image.fromarray(art), (996, 66), False, 10 ** 9, 0.03))
    if spec[0]:
        n, data, filt, size, mode, pal, _ = spec[0]
        got = Image.frombytes("P", size, zlib.decompress(data)) if pal else Image.open(io.BytesIO(data))
        if pal: got.putpalette(pal)
        px = got.convert("RGB").resize((996, 66)).getpixel((302, 51)); assert px[2] - px[0] > 150, f"blue marker lost: {px}"
    print(f"image search: gradient -> {best[2]} {best[0]} bytes at {best[3][0]}x{best[3][1]}; limit respected; worker entry ok")
    if EXTRA:
        pdf = pikepdf.new(); pdf.add_blank_page(page_size=(100, 100))
        text = "\n".join(f"q BT /F1 8 Tf 1 0 0 1 {j % 90} {j % 700} Tm (word {j} {hashlib.md5(str(j * 7).encode()).hexdigest()[:9]}) Tj ET Q" for j in range(4000)).encode()
        pdf.pages[0].Contents = pdf.make_stream(text); path = tempfile.mktemp(suffix=".pdf")
        pdf.save(path, compress_streams=True, recompress_flate=True); before = os.path.getsize(path)
        n7, s7 = deflate_extra(path)
        with pikepdf.open(path) as back: assert back.pages[0].Contents.read_bytes() == text, "the extra-compression pass must not change the content"
        assert n7 == 1 and os.path.getsize(path) < before, (n7, before, os.path.getsize(path))
        print(f"extra compression ({'7-Zip' if SEVENZ else 'zopfli'}): {before} -> {os.path.getsize(path)} bytes, content identical"); os.remove(path)
    else: print("extra compression: skipped (neither 7z nor zopfli found)")
    print("selftest ok")

def avail_ram():
    """free physical memory in bytes (Linux, Windows, macOS)"""
    if sys.platform == "win32":
        import ctypes
        class MS(ctypes.Structure):
            _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(n, ctypes.c_ulonglong) for n in ("tp", "ap", "tpf", "apf", "tv", "av", "aev")]
        m = MS(); m.len = ctypes.sizeof(m); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)); return int(m.ap)
    try:
        with open("/proc/meminfo") as f: return int([l for l in f if l.startswith("MemAvailable")][0].split()[1]) * 1024
    except Exception:  # macOS and others
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")

def rss():
    """this process's resident memory in bytes, 0 if unknown"""
    try:
        with open("/proc/self/statm") as f: return int(f.read().split()[1]) * 4096
    except Exception: return 0

def workers_for(px):
    """as many workers as fit in 70% of the free RAM; a worker needs roughly 25 bytes per pixel plus ~100 MB"""
    return max(1, min(os.cpu_count() or 1, int(avail_ram() * 0.7 // (25 * px + 100e6))))

def mb(b): return f"{b / 1048576:.1f} MB"

def hms(sec): return f"{int(sec // 60)}:{int(sec % 60):02d}"

class Reporter:
    """What the engine reports to. This base only keeps the state (steps, fractions, labels, the technical log);
    Progress draws it in a terminal and the PdfPiston window draws it in a window. Updates are plain attribute
    assignments (nanoseconds), so drawing can never slow the real work."""
    # (key, name, share of the overall bar): rough guesses of how long each step usually takes, only used for the piston
    STEPS = [("dedupe", "merge duplicate streams", 10), ("fonts", "slim embedded fonts", 5), ("content", "share repeated page content", 15),
             ("scan", "scan images", 5), ("locate", "locate images on pages", 3), ("images", "shrink images", 50),
             ("save", "save", 8), ("extra", "extra compression", 4)]

    def __init__(self):
        self.si, self.spent, self.st0, self.t0 = -1, {}, time.time(), time.time()  # current step index, seconds spent per finished step
        self.frac, self.label, self.info, self.recent, self.history = 0.0, "", {}, (), []  # frac None = unknown duration
        self.said, self.warned, self.debug, self.keys = [], set(), False, False

    def update(self, frac, label): self.label, self.frac = label, frac  # progress of the CURRENT step (None = unknown)
    def set(self, **kw): self.info = {**self.info, **kw}  # swap the whole dict: a drawing thread never sees it mid-change

    def step(self, key):
        """start a step: its own bar begins at 0, the overall piston moves on. Steps with nothing to do are simply never started."""
        if self.si >= 0: self.spent[self.si] = time.time() - self.st0
        self.label, self.frac, self.st0 = "", 0.0, time.time()
        self.si = [k for k, _, _ in self.STEPS].index(key)

    def overall(self):
        """0..1 across all steps: finished steps count in full, the current one by its own fraction (0 while unknown)"""
        done = sum(w for _, _, w in self.STEPS[:max(self.si, 0)]); cur = self.STEPS[self.si][2] * (self.frac or 0) if self.si >= 0 else 0
        return (done + cur) / sum(w for _, _, w in self.STEPS)

    def detail(self, text):
        """technical chatter: only shown in the details view"""
        self.recent = (self.recent + (text,))[-8:]; self.history.append(text)

    def say(self, text): self.said.append(text)  # the few lines that are always shown: the result

    def _warn(self, message, category=None, filename=None, lineno=None, file=None, line=None):
        """Python warnings (and log records) go to the details view, once each, instead of scribbling over the display"""
        text = f"warning: {message}"
        if text not in self.warned: self.warned.add(text); self.detail(text)

class Progress(Reporter):
    """Terminal progress bar drawn by its own thread at ~10 Hz. Press D to show/hide debug lines. All output goes
    through os.write, so worker processes never inherit (and re-flush) buffered text. On a terminal the default view is
    just the bars; per-image detail lines go to the D panel. Piped output: plain log lines, no bar."""
    def __init__(self):
        super().__init__()
        self.err_fd, self.old_warn, self.handler = None, None, None
        self.tty = bool(sys.stdout and sys.stdout.isatty())
        self.term, self.drawn = None, 0
        self.lock, self.stop = threading.Lock(), threading.Event()

    def step(self, key):
        super().step(key)
        if not self.tty: self.log(f"[{self.si + 1}/{len(self.STEPS)}] {self.STEPS[self.si][1]}")

    def detail(self, text):
        super().detail(text)
        if not self.tty: self.log(text)

    def say(self, text): self.log(text)

    @staticmethod
    def step_bar(f, el, w):
        """an ordinary bar [████░░░░]; a block sliding back and forth while the duration is unknown. Exactly w + 2 cells."""
        if f is None: pos = int(el * 10) % (w - 3); return "[" + "░" * pos + "███" + "░" * (w - 3 - pos) + "]"
        n = int(w * min(1.0, max(0.0, f))); return "[" + "█" * n + "░" * (w - n) + "]"

    def _w(self, s):
        data = s.encode()
        while data: data = data[os.write(1, data):]

    def _erase(self):
        if self.drawn: self._w("\r" + (f"\033[{self.drawn - 1}A" if self.drawn > 1 else "") + "\033[J"); self.drawn = 0

    def log(self, text=""):
        with self.lock: self._erase(); self._w(text + "\n")  # the next tick redraws the bar below it

    def _debug(self, width, el):
        lines, cur = [], ""
        marks = [(f"✓{k} {self.spent[i]:.0f}s" if i in self.spent else f"▶{k} {(self.frac or 0) * 100:.0f}%" if i == self.si else f"·{k}") for i, (k, _, _) in enumerate(self.STEPS)]
        for k, v in [("steps", " ".join(marks)), ("elapsed", hms(el)), ("RAM free", mb(avail_ram()))] + ([("main RSS", mb(rss()))] if rss() else []) + list(self.info.items()):
            item = f"{k}: {v}"
            if cur and len(cur) + len(item) + 5 > width - 3: lines.append(cur); cur = item
            else: cur = f"{cur}  |  {item}" if cur else item
        return ["  " + l for l in (lines + [cur])[:4]] + (["  recent:"] + ["    " + r for r in self.recent] if self.recent else [])

    @staticmethod
    def bar(f, el, bw):
        """A spinner (◐◑◒◓), a piston rod (━) pushing its head (┥) into the file (█, red like a PDF): the file shrinks as the
        work advances, which is what this program does to PDFs. f = None (unknown duration): the piston pumps back and forth.
        Always exactly bw + 1 visible cells."""
        if f is None: f = 1 - abs(1 - (el / 1.5) % 2)  # triangle wave 0..1..0
        rod = int((bw - 1) * min(1.0, max(0.0, f)))
        red, off = ("", "") if os.environ.get("NO_COLOR") else ("\033[31m", "\033[0m")
        return "◐◑◒◓"[int(el * 10) % 4] + "━" * rod + "┥" + red + "█" * (bw - 1 - rod) + off

    def _lines(self, width, rows, el):
        """what is on screen: [step bar] / [general piston bar] and, with D, the technical panel under them"""
        o = self.overall(); lines = []
        if self.si >= 0:  # an ordinary bar for the step that is running; its technical label only with D
            name = f"  {self.STEPS[self.si][1]}"; f = self.frac  # the bar first, its name to the right
            sw = max(8, min(24, width - len(name) - 8))
            lines.append((self.step_bar(f, el, sw) + ("" if f is None else f" {f * 100:3.0f}%") + name + (f"  {self.label}" if self.debug else ""))[:width - 1])
        tail = f" {o * 100:5.1f}%" + (f"  ETA {hms(el * (1 - o) / o)}" if o > 0.03 else "")
        lines.append(self.bar(o, el, max(10, min(40, width - len(tail) - 3))) + tail)  # the whole process
        if self.debug: lines += [l[:width - 1] for l in self._debug(width, el)]
        return lines[:max(1, rows - 1)]

    def _draw(self):
        lines = self._lines(shutil.get_terminal_size((80, 24)).columns, shutil.get_terminal_size((80, 24)).lines, time.time() - self.t0)
        with self.lock:
            self._erase(); self._w("\n".join(lines)); self.drawn = len(lines)

    def _run(self):
        import select
        while not self.stop.is_set():
            if self.keys:  # waits up to 0.1 s but wakes at once on a keypress
                if select.select([0], [], [], 0.1)[0] and b"d" in os.read(0, 64).lower(): self.debug = not self.debug
            else: self.stop.wait(0.1)
            self._draw()

    def __enter__(self):
        if self.tty:
            try:
                import termios, tty
                self.term = (termios, termios.tcgetattr(0)); tty.setcbreak(0)  # keys arrive without Enter and without echo
                self.keys = True
            except Exception: pass  # stdin is not a terminal (or Windows): no hotkey, bar still works
            self._w("\033[?25l")  # hide the cursor
            # Anything written to stderr while the bars are up would break their cursor bookkeeping (the bars would show twice):
            # warnings and log records are routed to the D panel, and stray writes from C libraries go to /dev/null.
            # The real stderr is restored on exit, so a crash still prints its traceback.
            self.old_warn, warnings.showwarning = warnings.showwarning, self._warn
            me = self
            class H(logging.Handler):
                def emit(self, r): me._warn(f"{r.name}: {r.getMessage()}")
            self.handler = H(); logging.getLogger().addHandler(self.handler)
            self.err_fd = os.dup(2); null = os.open(os.devnull, os.O_WRONLY); os.dup2(null, 2); os.close(null)
            self.thread = threading.Thread(target=self._run, daemon=True); self.thread.start()
        return self

    def __exit__(self, *exc):
        if self.tty:
            self.stop.set(); self.thread.join()
            with self.lock:
                self._erase()
                if self.debug and self.history: self._w("\n".join(self.history) + "\n")  # D was on: keep the technical log in the scrollback
            self._w("\033[?25h")
            if self.err_fd is not None: os.dup2(self.err_fd, 2); os.close(self.err_fd)
            if self.old_warn: warnings.showwarning = self.old_warn
            if self.handler: logging.getLogger().removeHandler(self.handler)
            if self.term: self.term[0].tcsetattr(0, self.term[0].TCSADRAIN, self.term[1])

class PistonError(Exception):
    """a problem the user should read (bad file...), not a bug"""

def _process(pdf, src, dst, slack, ppi, extra, P, ex, t0):
    log, say = P.detail, P.say  # log: technical (D panel only); say: always shown
    if P.keys: say("press D for technical details")
    P.step("dedupe")
    removed, freed = dedupe(pdf, P)
    if removed: log(f"duplicates: {len(removed)} streams were byte-identical copies of another ({mb(freed)}); each set merged into one")
    P.step("fonts")
    n_slim, n_fonts, font_saved = slim_fonts(pdf, removed, P)
    if n_fonts: log(f"embedded TrueType fonts slimmed: {n_slim} of {n_fonts}, saved about {mb(font_saved)} (hinting and unused tables dropped)")
    P.step("content")
    n_forms, n_used = share_content(pdf, P, ex=ex)
    if n_forms: log(f"repeated page content: {n_forms} shared forms replace {n_used} repeated blocks of text")
    # One cheap pass decides what is worth doing; the rest (1-bit masks, thousands of tiny tiles, absurdly large
    # images) is skipped, so files with hundreds of thousands of images neither crawl nor eat the RAM.
    P.step("scan")
    work, skipped, n_img, total = [], {}, 0, 0  # work: (raw bytes, "g4" | "photo", object)
    everything = pdf.objects
    for i, o in enumerate(everything):
        if i % 2048 == 0: P.update(i / len(everything), f"scanning objects {i}/{len(everything)}")
        if not (isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Image") or o.objgen in removed: continue
        size, px = len(o.read_raw_bytes()), int(o.Width) * int(o.Height)
        n_img += 1; total += size
        if (o.get("/ImageMask") or (int(o.get("/BitsPerComponent", 8)) == 1 and o.get("/ColorSpace") == "/DeviceGray")) \
                and o.get("/Filter") in (None, "/FlateDecode") and size >= MIN_G4:
            work.append((size, "g4", o)); continue  # 1-bit masks/bitmaps: lossless CCITT G4
        why = ("1-bit or stencil" if o.get("/ImageMask") or int(o.get("/BitsPerComponent", 8)) == 1 else
               "color-key /Mask" if "/Mask" in o else
               f"tiny (< {MIN_PX} px or < {MIN_BYTES // 1000} KB)" if px < MIN_PX or size < MIN_BYTES else
               "too big to decode safely" if px * 4 > avail_ram() * 0.4 else None)
        if why: skipped[why] = skipped.get(why, 0) + 1
        else: work.append((size, "photo", o))
    work.sort(key=lambda w: -w[0])  # biggest first, smallest last
    n_g4, n_photo = (sum(w[1] == k for w in work) for k in ("g4", "photo"))
    log(f"{src}: {mb(os.path.getsize(src))}, {len(pdf.pages)} pages, {n_img} images ({mb(total)} of image data)")
    log(f"to do, biggest first: {n_photo} photos, {n_g4} 1-bit images (CCITT G4); skipped: " + (", ".join(f"{v} {k}" for k, v in skipped.items()) or "none"))
    log(f"RAM available {mb(avail_ram())}, {os.cpu_count()} cores; ppi cap {ppi:g}, slack {slack:g}")
    if not work: say("nothing to shrink")
    place = {}
    if n_photo:
        P.step("locate"); P.update(None, "finding where each image is printed")
        place = placements(pdf)
        for _, kind, o in work:  # a soft mask is printed wherever its image is
            if kind == "photo" and "/SMask" in o and o.objgen in place: place[o.SMask.objgen] = place[o.objgen]
    P.step("images")
    saved = saved_g4 = done = n_done = 0  # progress is measured in bytes, so the bar and ETA stay honest when the queue starts with the heavy items
    total_work = sum(w[0] for w in work) or 1
    plan = {}  # photo -> (printed ppi, decoded size): cut to --ppi
    for idx, (orig, kind, o) in enumerate(work, 1):
        if kind == "photo":
            w0, h0 = int(o.Width), int(o.Height); eff = printed_ppi(w0, h0, place.get(o.objgen)); f = min(1.0, ppi / eff) if ppi and eff else 1.0
            plan[idx] = (eff, (max(1, round(w0 * f)), max(1, round(h0 * f))))
    k = workers_for(max([t[0] * t[1] for _, t in plan.values()] or [1]))  # as many workers as fit the biggest image
    inflight = {}  # future -> (index, object, original bytes, log line)

    def collect(block):
        nonlocal saved, done, n_done
        finished, _ = wait(list(inflight), timeout=None if block else 0, return_when=FIRST_COMPLETED)
        for fu in finished:
            idx, o, orig, head = inflight.pop(fu); best, info = fu.result()
            if best: apply(o, best)
            saved += orig - best[0] if best else 0; done += orig; n_done += 1
            res = (f"{best[2]} {best[3][0]}x{best[3][1]}" + (" (smoothed up by the viewer)" if best[6] else "")) if best else "nothing smaller passed, kept original"
            P.detail(head); P.detail(f"    -> {(best[0] if best else orig)/1024:.0f} KB  [{res}]" + (f"  (bars: ssim {info[2]:.3f}, badly-off pixels <= {info[3]:.1f}%)" if info else ""))
            P.set(best=f"{(best[0] if best else orig)/1024:.0f} KB", image=f"obj {o.objgen[0]}")
            P.update(done / total_work, f"{n_done}/{len(work)} images  saved {mb(saved)}")

    P.set(workers=k if n_photo else 0)
    for idx, (orig, kind, o) in enumerate(work, 1):
        if kind == "g4":  # quick and serial: runs here while the workers shrink photos
            d = to_g4(o); saved += d; saved_g4 += d; done += orig; n_done += 1
            P.update(done / total_work, f"{n_done}/{len(work)} images  saved {mb(saved)}")
        else:
            eff, target = plan[idx]; w0, h0 = int(o.Width), int(o.Height)
            while len(inflight) >= k: collect(True)  # a small window bounds the memory held in flight
            head = (f"[{idx}/{len(work)}] obj {o.objgen[0]}: {w0}x{h0} {str(o.get('/ColorSpace', '?')).lstrip('/')[:12]}, {orig/1024:.0f} KB" +
                    (f", printed at {eff:.0f} ppi" if eff else ", never drawn (no ppi cap)") + (f" -> cut to {target[0]}x{target[1]}" if target != (w0, h0) else ""))
            jpeg = o.get("/Filter") == Name.DCTDecode
            img = None if jpeg else load(o, target)
            if not jpeg and img is None: P.detail(head); P.detail("    skipped"); done += orig; n_done += 1; continue
            spec = ("jpeg", o.read_raw_bytes(), target, "/Decode" in o, orig, slack) if jpeg else ("pil", img, target, False, orig, slack)
            inflight[ex.submit(_shrink, spec)] = (idx, o, orig, head)
        collect(False)
    while inflight: collect(True)
    P.step("save"); P.update(None, "removing unused resources and saving (can take a minute on big files)")
    pdf.remove_unreferenced_resources()
    pikepdf.settings.set_flate_compression_level(9)  # slower than the default but ~4% smaller on page content
    pdf.save(dst, compress_streams=True, recompress_flate=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    if extra and EXTRA:
        P.step("extra"); P.update(0.0, "extra compression")
        n7, s7 = deflate_extra(dst, P, ex)
        log(f"extra compression ({'7-Zip' if SEVENZ else 'zopfli'}): {n7} streams re-encoded, saved about {mb(s7)}")
    else: log("extra compression skipped" + ("" if EXTRA else " (neither 7z nor zopfli found)"))
    if n_g4: log(f"1-bit images re-encoded as CCITT G4: {n_g4}, saved {mb(saved_g4)}")
    if n_photo: log(f"photos processed: {n_photo}, saved {mb(saved - saved_g4)}")
    log(f"images {mb(total)} -> {mb(total - saved)}")
    old_b, new_b = os.path.getsize(src), os.path.getsize(dst)
    say(f"{mb(old_b)} -> {mb(new_b)}  ({100 * (1 - new_b / old_b):.0f}% smaller)  in {hms(time.time() - t0)}  ->  {dst}")
    if resource:
        log(f"peak RAM: main process {mb(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024)}, "
            f"largest worker {mb(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024)}")
    return os.path.getsize(src), os.path.getsize(dst)

def process(src, dst, slack, ppi, P, extra=True):
    """The whole job: src -> dst. P is a Reporter (the terminal's Progress, or the PdfPiston window's). Returns (old bytes, new bytes)."""
    t0 = time.time()
    try:
        pdf = pikepdf.open(src)
    except (pikepdf.PdfError, OSError) as e:  # missing, truncated, corrupt or encrypted: say so instead of dumping a traceback
        raise PistonError(f"Cannot open {os.path.basename(src)}: the file is missing, damaged, truncated (an interrupted copy or download) or password-protected.\n({e})")
    if os.path.abspath(src) == os.path.abspath(dst): raise PistonError("the output would overwrite the input")
    try:
        with ProcessPoolExecutor(os.cpu_count() or 1, mp_context=multiprocessing.get_context("spawn")) as ex:  # one pool of fresh worker processes for every step (works the same on Windows)
            return _process(pdf, src, dst, slack, ppi, extra, P, ex, t0)
    finally:
        pdf.close()  # Windows keeps a file locked while it is open

def main(src, dst, slack, ppi, extra=True):
    with Progress() as P:
        P.say("PdfPiston \u2615  Enjoying it? Buy me a coffee, thank you! https://ko-fi.com/guillermovidal")
        try: process(src, dst, slack, ppi, P, extra)
        except PistonError as e: raise SystemExit(str(e))

if __name__ == "__main__":
    multiprocessing.freeze_support()  # needed when frozen into a Windows .exe: worker processes start the same program
    if sys.argv[1:] == ["--selftest"]: selftest(); sys.exit()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src"); ap.add_argument("dst")
    ap.add_argument("--slack", type=float, default=0.03, help="how far below a safe q80 JPEG's score an image may fall (default 0.03)")
    ap.add_argument("--ppi", type=float, default=150, help="max pixels per printed inch, 0 = no cap (default 150)")
    ap.add_argument("--fast", action="store_true", help="skip the final extra-compression step (quicker, ~4%% bigger)")
    if len(sys.argv) == 1:  # no arguments: show how to use it and what every setting defaults to
        ap.print_help()
        import inspect
        sh = inspect.signature(share_content).parameters
        print(f"""
Defaults
  options            --ppi {ap.get_default("ppi"):g}   --slack {ap.get_default("slack"):g}
  image sizes tried  {", ".join(f"{x:g}x" for x in SCALES)} of the (ppi-capped) size
  codecs tried       JPEG quality {", ".join(map(str, DCT_Q))}; palettes of {", ".join(map(str, PAL_N))} colours (each chain stops at its first failure; JPEG2000 never won in tests)
  quality bar        SSIM within slack of a q80 JPEG; badly-off-colour pixels (error > 32/255) at most 2x its share, floor 3%
  skipped images     under {MIN_PX} pixels or {MIN_BYTES // 1000} KB, stencil/colour-key masks, and anything too big to decode safely
  1-bit images       CCITT G4 for those of at least {MIN_G4} bytes
  shared content     chunks of ~{sh["M"].default} blocks, at least {sh["minlen"].default} bytes, only where it nets a saving
  fonts              TrueType subsets, replaced only if at least 10% smaller
  compression        Flate level 9, then a better deflate encoder ({'7-Zip' if SEVENZ else 'zopfli' if _zopfli else 'NONE found: step skipped'}); --fast skips it
  memory             bands of {BAND} rows; workers = as many as fit in 70% of free RAM (max {os.cpu_count()} cores)
Examples
  python3 squeeze.py in.pdf out.pdf
  python3 squeeze.py in.pdf out.pdf --ppi 100 --slack 0.06     smaller, softer
  python3 squeeze.py --selftest""")
        sys.exit(0)
    a = ap.parse_args()
    main(a.src, a.dst, a.slack, a.ppi, not a.fast)
