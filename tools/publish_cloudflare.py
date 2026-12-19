#!/usr/bin/env python3
"""Publica el meta del juego en Cloudflare (ps-backend: GET /meta/<archivo>).

Sube a R2 (bucket `ps-remote-media`, prefijo `meta/`) los 4 JSON del repo y los assets que
referencia `remote_content.json`. La copia que va a Cloudflare reescribe las URLs de assets
`raw.githubusercontent.com/fedeps3/phone-stories-meta/main/assets/...` a
`https://ps-backend.mittian.workers.dev/meta/assets/...` para que el build nuevo no dependa
de GitHub; el archivo del repo queda igual (espejo GH para builds <= 0.7.1, que leen raw).

Uso:
    python3 tools/publish_cloudflare.py [--check]

Requiere `CLOUDFLARE_API_TOKEN` y `CLOUDFLARE_ACCOUNT_ID` (si faltan, los lee de
`~/.hermes/.env`). El binario de wrangler sale de `WRANGLER` o del proyecto `Backend/`.
Al final verifica cada URL pública contra los bytes enviados (sha256).
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRANGLER = os.environ.get("WRANGLER") or os.path.expanduser(
    "~/Proyectos/PhoneStories/Backend/node_modules/.bin/wrangler"
)
BUCKET = "ps-remote-media"
PREFIX = "meta/"
PUBLIC_BASE = "https://ps-backend.mittian.workers.dev/meta/"
GH_ASSETS = "https://raw.githubusercontent.com/fedeps3/phone-stories-meta/main/assets/"
CF_ASSETS = PUBLIC_BASE + "assets/"
JSONS = ["version", "overrides.json", "remote_content.json", "subscribers.json"]
ASSET_TYPES = {
    "webp": "image/webp",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "ogg": "audio/ogg",
    "mp3": "audio/mpeg",
}


def load_env() -> None:
    if os.environ.get("CLOUDFLARE_API_TOKEN") and os.environ.get("CLOUDFLARE_ACCOUNT_ID"):
        return
    env_path = os.path.expanduser("~/.hermes/.env")
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.startswith("CLOUDFLARE_") and not os.environ.get(key):
                os.environ[key] = value


def cf_remote_content_text(tmp_dir: str) -> tuple:
    """Devuelve (texto reescrito, {nombre_asset: ruta_local})."""
    src = os.path.join(ROOT, "remote_content.json")
    with open(src, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    assets = {}
    for name, entry in (doc.get("assets") or {}).items():
        if isinstance(entry, dict) and isinstance(entry.get("url"), str):
            url = entry["url"]
            if url.startswith(GH_ASSETS):
                url = CF_ASSETS + url[len(GH_ASSETS):]
                entry["url"] = url
            if url.startswith(CF_ASSETS):
                fname = url[len(CF_ASSETS):].split("?", 1)[0]
                local = os.path.join(ROOT, "assets", fname)
                if not os.path.exists(local):
                    raise SystemExit(f"FALTA asset referenciado por remote_content.json: {local}")
                assets["assets/" + fname] = local
    out = os.path.join(tmp_dir, "remote_content.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return out, assets


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    load_env()
    if not os.path.exists(WRANGLER):
        print(f"no existe wrangler en {WRANGLER} (exportá WRANGLER=...)")
        return 2

    tmp_dir = tempfile.mkdtemp(prefix="ps-meta-cf-")
    uploads = []  # (key, path, content_type)
    for name in JSONS:
        if name == "remote_content.json":
            path, assets = cf_remote_content_text(tmp_dir)
        else:
            path = os.path.join(ROOT, name)
        with open(path, "r", encoding="utf-8") as fh:
            json.load(fh)  # revienta si el JSON está roto
        uploads.append((name, path, "application/json; charset=utf-8"))
        if name == "remote_content.json":
            for key, apath in sorted(assets.items()):
                ext = apath.rsplit(".", 1)[-1].lower()
                uploads.append((key, apath, ASSET_TYPES.get(ext, "application/octet-stream")))

    print(f"Meta a publicar en {PUBLIC_BASE}: {len(uploads)} objetos")
    for key, path, ctype in uploads:
        print(f"  {key:42s} {os.path.getsize(path):>9d}b  {ctype}")
    if check_only:
        return 0

    for key, path, ctype in uploads:
        cmd = [
            WRANGLER, "r2", "object", "put", f"{BUCKET}/{PREFIX}{key}",
            "--file", path, "--content-type", ctype, "--force", "--remote",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            print(f"FALLO subiendo {key}:\n{res.stdout}\n{res.stderr}")
            return 1
        print(f"  subido {key}")

    bad = 0
    for key, path, _ctype in uploads:
        want = sha256_file(path)
        try:
            req = urllib.request.Request(
                PUBLIC_BASE + key, headers={"User-Agent": "ps-meta-publish/1.0"}
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read()
                ctype = resp.headers.get("content-type", "")
                status = resp.status
        except Exception as exc:  # noqa: BLE001
            print(f"VERIFY FAIL {key}: {exc}")
            bad += 1
            continue
        got = hashlib.sha256(body).hexdigest()
        ok = status == 200 and got == want
        if not ok:
            bad += 1
        print(f"  verify {'OK' if ok else 'FAIL'} {key} status={status} type={ctype} bytes={len(body)}")
    print("RESULT", "OK" if bad == 0 else f"{bad} FAIL")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
