"""patch_portal_icon.py - the yellow SDI Live icon on phones, without a full portal release (30 Nov 2026).

James: "I need the users to have the yellow icon." A phone saving SDI Live to its home screen fetches the icon and the
app manifest on its own, without the Microsoft sign-in, so the portal answered with the sign-in page and the phone drew
a plain icon. This adds the one change from the portal branch (ClaudeVision d98114fa) to the portal's sameday_proxy.py
on the server: those five logo/manifest files are given out without sign-in, read-only. Nothing else changes.

Run on the server (10.0.0.5), then restart the SDIIntelligence service:
    python patch_portal_icon.py                       patch C:\\ClaudeVision\\sdi-intelligence-backend\\sameday_proxy.py
    python patch_portal_icon.py --check               only say whether it is needed
    python patch_portal_icon.py PATH                  another copy of sameday_proxy.py

A backup is kept beside it (sameday_proxy.py.bak-icon-<time>). The patched text is compiled before it is kept; if it
doesn't compile, the original is put back. Running it twice changes nothing.
"""
import os
import re
import shutil
import sys
from datetime import datetime

DEFAULT = r"C:\ClaudeVision\sdi-intelligence-backend\sameday_proxy.py"

BLOCK = '''# 30 Nov 2026 (James: the iPhone home-screen icon is "not yellow"). When an iPhone or Android phone saves SDI Live to
# its home screen it fetches the icon and the app manifest on its own, without the sign-in, so they came back as the
# sign-in page and the phone drew a plain icon instead. These are only the SDI Live logo pictures and the app's name
# and colours - no one's data - so they are given to anyone, read-only.
OPEN_FILES = frozenset(PREFIX + "/pwa/" + n for n in
                       ("icon-180.png", "icon-192.png", "icon-512.png", "mark.png", "manifest.webmanifest"))


'''
CHECK = '''    if request.method in ("GET", "HEAD") and request.url.path in OPEN_FILES:
        return None
'''
REFUSAL = re.compile(r'(?m)^def refusal\(request(?:: Request)?\):\n(?:    """(?:.|\n)*?"""\n)?')


def patch(text):
    """-> (new text, message); new text is None when nothing should be written."""
    if "OPEN_FILES" in text:
        return None, "already done - the icon fix is in this file"
    if not re.search(r"(?m)^PREFIX = ", text):
        return None, "STOP: this file has no PREFIX line - it isn't the sameday_proxy.py expected; nothing changed"
    m = REFUSAL.search(text)
    if not m:
        return None, "STOP: couldn't find refusal() in this file; nothing changed"
    return text[:m.start()] + BLOCK + m.group(0) + CHECK + text[m.end():], "patched"


def main(argv=None):
    args = [a for a in (argv if argv is not None else sys.argv[1:])]
    only_check = "--check" in args
    args = [a for a in args if a != "--check"]
    path = args[0] if args else DEFAULT
    if not os.path.exists(path):
        print(f"STOP: no file at {path}")
        return 2
    raw = open(path, "rb").read()
    crlf = b"\r\n" in raw
    text = raw.decode("utf-8").replace("\r\n", "\n")
    new, msg = patch(text)
    if new is None:
        print(msg)
        return 0 if msg.startswith("already") else 2
    if only_check:
        print("needed - run again without --check to apply it")
        return 0
    backup = f"{path}.bak-icon-{datetime.now():%Y%m%d-%H%M%S}"
    shutil.copy2(path, backup)
    data = new.replace("\n", "\r\n") if crlf else new
    with open(path, "wb") as fh:
        fh.write(data.encode("utf-8"))
    try:
        compile(new, path, "exec")
    except SyntaxError as e:
        shutil.copy2(backup, path)
        print(f"STOP: the patched file didn't compile, so the original was put back ({e})")
        return 1
    print(f"patched {path}\nbackup  {backup}\nNow restart the SDIIntelligence service.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
