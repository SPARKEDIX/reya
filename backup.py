"""REYA backup/restore — poora setup ek encrypted file me.
#
#   py backup.py backup [password]   -> reya-backup-<date>.zip (cwd me)
#   py backup.py restore <file> [password]
#
# Andar: config/*.json (phone_id+secret, devices, alias, index, api keys).
# Bahar: adb_apps cache (dobara ban jayega), missions (bada samaan).
# Bina password: REYA_BACKUP_PASS env ya poochhega (khali = bina encryption warning).
#
# Restore = git-clone-ke-baad ek command me wapas. Phone-side restore
# (agent push + provision + start) ke liye D:/REYA-Tools/serve + wireless
# debugging wala flow hai (docs: termux Agent-Start).
"""

import base64
import getpass
import hashlib
import json
import sys
import zipfile
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CFG_DIR = BASE_DIR / "config"

INCLUDE = [
    "termux.json",
    "adb_devices.json",
    "app_alias.json",
    "app_index.json",
    "api_keys.json",
    "router.json",
    "router_devices.json",
]

MANIFEST_NAME = "_manifest.json"


def _fernet(password: str):
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(password.encode()).digest())
    return Fernet(key)


def _password(arg: str | None) -> str:
    if arg:
        return arg
    env = __import__("os").environ.get("REYA_BACKUP_PASS", "")
    if env:
        return env
    try:
        return getpass.getpass("Backup password (khali = no encryption): ")
    except Exception:
        return ""


def do_backup(password: str) -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out = BASE_DIR / f"reya-backup-{stamp}.zip"
    manifest = {"at": stamp, "files": [], "encrypted": bool(password)}
    data = dict()
    for name in INCLUDE:
        p = CFG_DIR / name
        if p.exists():
            data[name] = p.read_text(encoding="utf-8")
            manifest["files"].append(name)
    if not data:
        raise RuntimeError("config/ me kuch nahi mila — galat folder?")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
        for name, text in data.items():
            blob = text.encode("utf-8")
            if password:
                blob = _fernet(password).encrypt(blob)
                name = name + ".enc"
            z.writestr("cfg/" + name, blob)
    return out


def do_restore(path: Path, password: str) -> list[str]:
    restored: list[str] = []
    with zipfile.ZipFile(path, "r") as z:
        manifest = json.loads(z.read(MANIFEST_NAME).decode("utf-8"))
        for entry in z.namelist():
            if not entry.startswith("cfg/") or entry == "cfg/":
                continue
            raw = z.read(entry)
            name = entry[len("cfg/"):]
            if name.endswith(".enc"):
                if not password:
                    raise RuntimeError(
                        "Backup encrypted hai — password do (arg ya REYA_BACKUP_PASS).")
                try:
                    raw = _fernet(password).decrypt(raw)
                except Exception:
                    raise RuntimeError("Galat password.")
                name = name[: -len(".enc")]
            # Safety: sirf manifest wali + jaani-pehchani files
            if name not in INCLUDE and name not in manifest.get("files", []):
                print(f"  skip (anjaan): {name}")
                continue
            (CFG_DIR / name).write_text(raw.decode("utf-8"), encoding="utf-8")
            restored.append(name)
    return restored


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("backup", "restore"):
        print(__doc__)
        return 2
    try:
        return _main(argv)
    except RuntimeError as e:
        print(f"Error: {e}")
        return 1


def _main(argv: list[str]) -> int:
    if argv[1] == "backup":
        pw = _password(argv[2] if len(argv) > 2 else None)
        if not pw:
            print("WARNING: bina encryption backup — file kisi ko mat dena.")
        out = do_backup(pw)
        print(f"Backup ho gaya: {out.name}")
        return 0
    path = Path(argv[2] if len(argv) > 2 else "")
    if not path.exists():
        print(f"File nahi mili: {path}")
        return 1
    pw = _password(argv[3] if len(argv) > 3 else None)
    restored = do_restore(path, pw)
    print(f"Restore ho gaya ({len(restored)} files): " + ", ".join(restored))
    print("Phone-side: wireless debugging ON karke agent push + provision + start karo.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
