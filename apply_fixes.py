#!/usr/bin/env python3
"""Apply or undo the Creality K1 config fixes. Run this on the printer."""
import argparse
import difflib
import glob
import json
import os
import platform
import re
import shutil
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
API = "http://127.0.0.1:7125"
CONFIG = "/usr/data/printer_data/config"
HELPER = "/usr/data/helper-script/files"
INSTALL_DIR = "/usr/data/k1-klipper-fixes"
IDLE = ("standby", "complete", "cancelled")
SAVE_CONFIG = re.compile(r"^#\*# <-+ SAVE_CONFIG", re.M)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def split_sections(text):
    """Split into [header, text] pairs; the first header is empty."""
    sections = [["", ""]]
    for line in text.splitlines(True):
        match = re.match(r"\[([^\]]+)\]", line)
        if match:
            sections.append([match.group(1).strip(), ""])
        sections[-1][1] += line
    return sections


def has_section(text, name):
    return any(header == name for header, _ in split_sections(text))


def comment_out(body):
    return "".join(
        "#" + line if line.strip() and not line.startswith("#") else line
        for line in body.splitlines(True))


def disable_soc_fan(text):
    return "".join(
        comment_out(body) if header == "temperature_fan soc_fan" else body
        for header, body in split_sections(text))


def fix_chamber_section(header, body, replacement):
    if header == "temperature_fan chamber_fan":
        return comment_out(body)
    if header == "gcode_macro M141":
        return replacement
    if header == "gcode_macro M191":
        return body.replace('SENSOR="temperature_fan chamber_fan"',
                            'SENSOR="temperature_sensor chamber_temp"')
    return body


def fix_chamber_fan(text, replacement):
    if not has_section(text, "temperature_fan chamber_fan"):
        return text
    return "".join(fix_chamber_section(header, body, replacement)
                   for header, body in split_sections(text))


def add_missing_macros(text, macros, existing):
    block = "".join(body for header, body in split_sections(macros)
                    if header and header not in existing)
    if not block:
        return text
    marker = SAVE_CONFIG.search(text)
    if marker:
        return text[:marker.start()] + block + text[marker.start():]
    return text.rstrip("\n") + "\n\n" + block


def remove_macros(text, macros):
    """Remove the macros this tool added, unless they were changed since."""
    kept = []
    for header, body in split_sections(macros):
        if not header or not has_section(text, header):
            continue
        match = re.search(r"^%s[ \t]*(?:\n(?:\n(?!\n*[ \t]+\S)|(?=\S)|\Z)|\Z)"
                          % re.escape(body.rstrip()), text, flags=re.M)
        if not match:
            kept.append(header)
            continue
        before, after = text[:match.start()], text[match.end():]
        text = before + after if after else before.rstrip("\n") + "\n"
    return text, kept


def undo_fans(text, original, replacement):
    """Put the original sections back, and list the ones that were edited."""
    edited = []
    for header, body in split_sections(original):
        fixed = fix_chamber_section(header, disable_soc_fan(body), replacement)
        if fixed == body:
            continue
        # The first version also turned the empty lines at the end into "#".
        match = re.search(re.escape(fixed.rstrip()) + r"\n(?:#?[ \t]*\n)*",
                          text)
        if match:
            text = text[:match.start()] + body + text[match.end():]
        elif body.rstrip() not in text:
            edited.append(header)
    return text, edited


def config_sections(config):
    """Return every active section, ignoring backups and hidden files."""
    found = set()
    for root, _, names in os.walk(config):
        for name in names:
            if (name.endswith(".cfg") and not name.startswith(".")
                    and not re.match(r"printer-\d{8}_", name)):
                found.update(header for header, _ in
                             split_sections(read(os.path.join(root, name))))
    return found


def plan(config):
    """Return {path: (old text, new text)} for the files that need changes."""
    printer = os.path.join(config, "printer.cfg")
    fans = os.path.join(config, "Helper-Script", "fans-control.cfg")
    sections = config_sections(config)
    changes = {}
    if os.path.exists(fans):
        old = read(fans)
        new = disable_soc_fan(old)
        if {"output_pin fan1", "temperature_sensor chamber_temp"} <= sections:
            new = fix_chamber_fan(
                new, read(os.path.join(HERE, "macros", "chamber_fan.cfg")))
        else:
            print("Skipping the chamber fan fix: [output_pin fan1] or "
                  "[temperature_sensor chamber_temp] is missing")
        if new != old:
            changes[fans] = (old, new)
    old = read(printer)
    new = add_missing_macros(
        old, read(os.path.join(HERE, "macros", "unsupported_commands.cfg")),
        sections)
    if new != old:
        changes[printer] = (old, new)
    return changes


def plan_uninstall(config):
    """Return {path: (old text, new text, link target or None)} and the
    backups that are no longer needed."""
    printer = os.path.join(config, "printer.cfg")
    fans = os.path.join(config, "Helper-Script", "fans-control.cfg")
    changes, backups = {}, []

    if os.path.exists(fans) and not os.path.islink(fans):
        old = read(fans)
        replacement = read(os.path.join(HERE, "macros", "chamber_fan.cfg"))
        stamped = sorted(path for path in glob.glob(glob.escape(fans) + ".bak-*")
                         if re.search(r"\.bak-\d{8}-\d{6}$", path))
        helper = [os.path.join(root, "fans-control.cfg")
                  for root, _, names in os.walk(HELPER)
                  if "fans-control.cfg" in names]
        originals = [text for text in map(read, stamped + helper)
                     if has_section(text, "temperature_fan soc_fan")]
        is_fixed = ("#[temperature_fan soc_fan]" in old
                    or replacement.rstrip() in old)
        edited = []
        for original in originals:
            new, edited = undo_fans(old, original, replacement)
            if not edited:
                break
        if is_fixed and not originals:
            sys.exit("Stopped: there is no backup of %s to restore from. "
                     "Reinstall the Helper Script's fan control macros "
                     "instead" % fans)
        if is_fixed and edited:
            sys.exit("Stopped: these sections of %s were edited after the fix, "
                     "so undo them by hand: %s" % (fans, ", ".join(edited)))
        if originals and not edited:
            if new != old:
                link = helper[0] if helper and new == original else None
                changes[fans] = (old, new, link)
            backups = [path for path in stamped if undo_fans(
                read(path), original, replacement) == (original, [])]

    old = read(printer)
    new, kept = remove_macros(
        old, read(os.path.join(HERE, "macros", "unsupported_commands.cfg")))
    if new != old:
        changes[printer] = (old, new, None)
    for header in kept:
        print("Keeping [%s]: it isn't the version this tool adds" % header)
    return changes, backups


def call(path, method="GET"):
    request = urllib.request.Request(API + path, method=method)
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())["result"]


def check_model(force):
    """The K1 family and K2 SE are MIPS; the K2, K2 Pro and K2 Plus are ARM."""
    machine = platform.machine()
    if not machine.startswith("mips") and not force:
        sys.exit("Stopped: this isn't a K1-family printer (processor: %s). The "
                 "K2, K2 Pro and K2 Plus are not supported. Use --force to run "
                 "anyway" % machine)


def check_ready():
    status = call("/printer/objects/query?print_stats"
                  "&configfile=save_config_pending")["status"]
    if status["print_stats"]["state"] not in IDLE:
        sys.exit("Stopped: the printer is not idle")
    if status["configfile"]["save_config_pending"]:
        sys.exit("Stopped: there are unsaved config changes that a restart "
                 "would discard. Run SAVE_CONFIG or FIRMWARE_RESTART first")


def restart():
    call("/printer/firmware_restart", "POST")
    info = {"state": "unknown", "state_message": ""}
    for _ in range(25):
        time.sleep(3)
        try:
            info = call("/printer/info")
        except OSError:
            continue
        if info["state"] in ("ready", "error", "shutdown"):
            break
    print("Klipper: %s. %s" % (info["state"], info["state_message"]))
    return info["state"] == "ready"


def replace_file(path, text):
    """Write a regular file, replacing a symlink instead of its target."""
    with open(path + ".new", "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path + ".new", 0o644)
    os.replace(path + ".new", path)


def put_back(path, text, link):
    if link:
        os.symlink(link, path + ".new")
        os.replace(path + ".new", path)
    else:
        replace_file(path, text)


def remove_install_dir():
    """Delete only the files the README copies, and only from its folder."""
    if os.path.realpath(HERE) != INSTALL_DIR:
        return
    for name in ("apply_fixes.py", "macros/chamber_fan.cfg",
                 "macros/unsupported_commands.cfg"):
        os.remove(os.path.join(HERE, name))
    for folder in (os.path.join(HERE, "macros"), HERE):
        try:
            os.rmdir(folder)
        except OSError:
            print("Kept %s: it has other files in it" % folder)
            return


def show(changes):
    for path, (old, new) in changes.items():
        print("".join(difflib.unified_diff(
            old.splitlines(True), new.splitlines(True), path, path + " (new)")))


def uninstall(config, dry_run):
    changes, backups = plan_uninstall(config)
    show({path: change[:2] for path, change in changes.items()})
    for path, (_, _, link) in changes.items():
        if link:
            print("%s becomes a link to %s again" % (path, link))
    for path in backups:
        print("Backup to delete: %s" % path)
    if dry_run:
        print("Dry run: nothing was changed")
        return
    if changes:
        check_ready()
        for path, (_, new, link) in changes.items():
            put_back(path, new, link)
        if not restart():
            for path, (old, _, _) in changes.items():
                replace_file(path, old)
            print("Klipper did not start, so the fixes were put back")
            restart()
            sys.exit(1)
    for path in backups:
        os.remove(path)
    remove_install_dir()
    print("Uninstalled" if changes else "The fixes were not in the config")
    old = [path for path in glob.glob(
        glob.escape(os.path.join(config, "printer.cfg")) + ".bak-*")
        if re.search(r"\.bak-\d{8}-\d{6}$", path)]
    if old:
        print("These backups may come from an earlier version of this tool or "
              "from something else. Delete them if you don't need them:")
        print("\n".join("  " + path for path in sorted(old)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="show the changes without applying them")
    parser.add_argument("--config", default=CONFIG,
                        help="config folder (default: %(default)s)")
    parser.add_argument("--force", action="store_true",
                        help="run on unsupported printers, such as the K2")
    parser.add_argument("--uninstall", action="store_true",
                        help="undo the fixes and remove this tool")
    args = parser.parse_args()
    if args.uninstall:
        uninstall(args.config, args.dry_run)
        return
    check_model(args.force)
    changes = plan(args.config)
    if not changes:
        print("Nothing to do: all fixes are already in place")
        return
    show(changes)
    if args.dry_run:
        print("Dry run: nothing was changed")
        return

    check_ready()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for path in changes:
        shutil.copyfile(path, "%s.bak-%s" % (path, stamp))
    for path, (_, new) in changes.items():
        replace_file(path, new)
    if not restart():
        for path, (old, _) in changes.items():
            replace_file(path, old)
        print("Klipper did not start, so the old config was restored")
        restart()
        sys.exit(1)
    for path in changes:
        backup = "%s.bak-%s" % (path, stamp)
        if os.path.basename(path) == "printer.cfg":
            os.remove(backup)
        else:
            print("Backup, needed to uninstall: %s" % backup)
    print("Done")


if __name__ == "__main__":
    main()
