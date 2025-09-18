# -*- coding: utf-8 -*-
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import exifread
from PIL import Image, ImageFile

ImageFile.LOAD_TRUNCATED_IMAGES = True

XMP_RE = re.compile(rb"<x:xmpmeta[\s\S]*?</x:xmpmeta>", re.IGNORECASE)
SIDECAR_EXT = ".xmp"
IMAGE_EXTS = {".jpg",".jpeg",".png",".webp",".tif",".tiff",".bmp",".gif",".heic",".avif",".cr2",".nef",".arw",".rw2",".orf"}

def _hash_file(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def _read_bytes(path: Path) -> bytes:
    with path.open("rb") as f:
        return f.read()

def _extract_xmp_from_bytes(data: bytes) -> Optional[str]:
    m = XMP_RE.search(data)
    if m:
        try:
            return m.group(0).decode("utf-8", "replace")
        except Exception:
            return None
    return None

def _read_xmp_sidecar(path: Path) -> Optional[str]:
    side = path.with_suffix(SIDECAR_EXT)
    if side.exists():
        try:
            return side.read_text(encoding="utf-8")
        except Exception:
            return None
    return None

def _exif_to_dict(tags: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in tags.items():
        try:
            out[k] = str(v)
        except Exception:
            out[k] = None
    return out

def _pil_exif(image: Image.Image) -> Dict[str, Any]:
    try:
        if hasattr(image, "getexif"):
            ex = image.getexif()
            if ex:
                return {str(k): str(v) for k, v in ex.items()}
    except Exception:
        pass
    return {}

def _iptc_from_pillow_info(image: Image.Image) -> Optional[Dict[str, Any]]:
    try:
        iptc = image.info.get("iptc")
        if not iptc:
            return None
        if isinstance(iptc, dict):
            return {str(k): str(v) for k, v in iptc.items()}
        return {"raw_len": len(iptc)}
    except Exception:
        return None

def _safe_datetime(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    m = re.match(r"(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s)
    if m:
        try:
            dt = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6]))
            return dt.isoformat()
        except Exception:
            return s
    return s

def _mime_from_ext(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".jpg":"image/jpeg",".jpeg":"image/jpeg",".png":"image/png",".webp":"image/webp",
        ".tif":"image/tiff",".tiff":"image/tiff",".bmp":"image/bmp",".gif":"image/gif",
        ".heic":"image/heic",".avif":"image/avif"
    }.get(ext, "image/unknown")

def _scan_one(path: Path, args: argparse.Namespace) -> Dict[str, Any]:
    rec: Dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "ext": path.suffix.lower(),
        "size": path.stat().st_size if path.exists() else None,
        "mime": _mime_from_ext(path),
        "width": None,
        "height": None,
        "mode": None,
        "hash_md5": None,
        "hash_sha256": None,
        "exif": {},
        "exif_pil": {},
        "xmp_inline": None,
        "xmp_sidecar": None,
        "iptc": None,
        "datetime_original": None,
        "orientation": None
    }

    data = None
    if args.hash or args.hash_alg in ("md5","sha256"):
        if args.hash or args.hash_alg == "md5":
            rec["hash_md5"] = _hash_file(path, "md5")
        if args.hash or args.hash_alg == "sha256":
            rec["hash_sha256"] = _hash_file(path, "sha256")

    try:
        with Image.open(path) as im:
            rec["width"], rec["height"] = im.size
            rec["mode"] = im.mode
            rec["exif_pil"] = _pil_exif(im)
            iptc = _iptc_from_pillow_info(im)
            if iptc:
                rec["iptc"] = iptc
            if im.info.get("orientation"):
                rec["orientation"] = str(im.info.get("orientation"))
    except Exception:
        pass

    try:
        with path.open("rb") as f:
            tags = exifread.process_file(f, details=False)
            exif = _exif_to_dict(tags)
            rec["exif"] = exif
            rec["datetime_original"] = _safe_datetime(exif.get("EXIF DateTimeOriginal") or exif.get("Image DateTime"))
    except Exception:
        pass

    try:
        if data is None:
            data = _read_bytes(path)
        xmp_inline = _extract_xmp_from_bytes(data)
        if xmp_inline:
            rec["xmp_inline"] = xmp_inline
    except Exception:
        pass

    try:
        xmp_side = _read_xmp_sidecar(path)
        if xmp_side:
            rec["xmp_sidecar"] = xmp_side
    except Exception:
        pass

    if args.fields:
        wanted = set(args.fields)
        rec = {k: v for k, v in rec.items() if k in wanted}
    return rec

def _iter_paths(inputs: List[str], recursive: bool, include_exts: Optional[List[str]]) -> Iterable[Path]:
    exts = {e.lower() for e in include_exts} if include_exts else None
    for spec in inputs:
        p = Path(spec)
        if p.is_dir():
            glob = "**/*" if recursive else "*"
            for fp in p.glob(glob):
                if fp.is_file():
                    if exts:
                        if fp.suffix.lower() in exts:
                            yield fp
                    else:
                        if fp.suffix.lower() in IMAGE_EXTS:
                            yield fp
        else:
            matched = list(Path(p.parent if p.parent != Path("") else ".").glob(p.name))
            if matched:
                for fp in matched:
                    if fp.is_file():
                        if exts:
                            if fp.suffix.lower() in exts:
                                yield fp
                        else:
                            if fp.suffix.lower() in IMAGE_EXTS:
                                yield fp
            elif p.is_file():
                yield p

def _write_json(objs: List[Dict[str,Any]], out_path: Optional[str], json_lines: bool, indent: int) -> None:
    if json_lines:
        if out_path and out_path != "-":
            with open(out_path, "w", encoding="utf-8", newline="\\n") as f:
                for obj in objs:
                    f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\\n")
        else:
            for obj in objs:
                sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\\n")
        return
    text = json.dumps(objs, ensure_ascii=False, indent=indent) + "\\n"
    if out_path and out_path != "-":
        with open(out_path, "w", encoding="utf-8", newline="\\n") as f:
            f.write(text)
    else:
        sys.stdout.write(text)

def _write_csv(objs: List[Dict[str,Any]], out_path: Optional[str]) -> None:
    rows = []
    for o in objs:
        row = {}
        for k, v in o.items():
            if isinstance(v, (dict, list)):
                row[k] = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            else:
                row[k] = v
        rows.append(row)
    keys = sorted({k for r in rows for k in r.keys()})
    if out_path and out_path != "-":
        with open(out_path, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
    else:
        w = csv.DictWriter(sys.stdout, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="imagemeta",
        description="Image Metadata Extractor with batch support",
        add_help=True
    )
    io_g = p.add_argument_group("I/O")
    io_g.add_argument("inputs", nargs="+", help="Files, folders, or globs")
    io_g.add_argument("-o","--out","--output",dest="out",default="-",help="Output file path (default: stdout). Use '-' for stdout.")

    scan_g = p.add_argument_group("Scanning")
    scan_g.add_argument("-r","--recursive",action="store_true",help="Recurse into folders.")
    scan_g.add_argument("--ext",dest="exts",action="append",help="Restrict to these extensions (e.g. --ext .jpg --ext .png).")

    fmt_g = p.add_argument_group("Format")
    fmt_g.add_argument("--to",choices=["json","jsonl","csv"],default="json",help="Output format (default: json).")
    fmt_g.add_argument("--json-indent",type=int,default=2,help="JSON indent (default: 2).")
    fmt_g.add_argument("--fields",nargs="+",help="Limit to specific top-level fields (e.g. path width height exif).")

    hash_g = p.add_argument_group("Hashes")
    hash_g.add_argument("--hash",action="store_true",help="Compute both MD5 and SHA-256.")
    hash_g.add_argument("--hash-alg",choices=["md5","sha256"],default=None,help="Compute a single hash.")

    p.add_argument("-j","--jobs",type=int,default=os.cpu_count() or 4,help="Parallel workers (default: CPU count).")
    p.add_argument("-q","--quiet",action="store_true",help="Suppress non-error diagnostics.")
    p.add_argument("--version",action="version",version="imagemeta 0.1.0")
    return p.parse_args(argv)

def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    paths = list(_iter_paths(args.inputs, args.recursive, args.exts))
    if not paths:
        print("error: no matching images found", file=sys.stderr)
        return 2
    if not args.quiet:
        print(f"scanning {len(paths)} file(s)...", file=sys.stderr)

    results: List[Dict[str,Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as ex:
        futs = {ex.submit(_scan_one, p, args): p for p in paths}
        for fut in as_completed(futs):
            try:
                rec = fut.result()
                results.append(rec)
            except Exception as e:
                print(f"warn: failed {futs[fut]}: {e}", file=sys.stderr)

    if args.to == "json":
        _write_json(results, args.out, json_lines=False, indent=args.json_indent)
    elif args.to == "jsonl":
        _write_json(results, args.out, json_lines=True, indent=0)
    else:
        _write_csv(results, args.out)

    return 0

if __name__ == "__main__":
    raise SystemExit(main())
