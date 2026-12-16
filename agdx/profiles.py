"""Named game profiles: per-profile loader settings, F:/G: saves and Wine prefix.

A profile is a folder under ``<data>/profiles/<name>``::

    mkdxhook.ini       controls and options (the file the loader reads)
    saves/F, saves/G   the game's own data drives
    pfx/               an optional Wine prefix of its own

Without a ``pfx`` folder the profile uses the data folder's prefix, which is
already set up; ``profiles prefix NAME --own`` gives it a separate one.

The default profile is the data folder itself, exactly as before profiles
existed, so ``--data`` and the offline Banapass cards keep working unchanged.
Cards, clones, the built game, the identity token and the launcher settings are
shared by every profile; only the three things above move.
"""
import argparse
import os
import shutil
import sys

from . import paths

RESERVED = "default"          # always means the data folder itself
MAX_NAME = 48
WINDOWS_DEVICES = {"con", "prn", "aux", "nul",
                   *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class ProfileError(Exception):
    pass


def normalize(name):
    """The stored name: '' for the default profile, also spelled 'default'."""
    name = (name or "").strip()
    return "" if name.lower() == RESERVED else name


def validate(name):
    """Returns the normalized name or raises ProfileError.

    Names are portable on purpose: they become a folder name on Linux and
    Windows and travel through the command line and desktop files.
    """
    name = normalize(name)
    if not name:
        return ""
    if len(name) > MAX_NAME:
        raise ProfileError(f"profile name is too long (max {MAX_NAME} characters)")
    if name.startswith("-"):
        raise ProfileError("profile names can't start with a dash")
    if name.startswith(".") or name.endswith("."):
        raise ProfileError("profile names can't start or end with a dot")
    if any(not (c.isascii() and (c.isalnum() or c in "._-")) for c in name):
        raise ProfileError("profile names use only letters, numbers, '.', '-' and '_'")
    if name.split(".")[0].lower() in WINDOWS_DEVICES:
        raise ProfileError(f"'{name}' is a reserved device name on Windows")
    return name


def profiles_dir():
    return os.path.join(paths.DATA, "profiles")


def folder(name):
    """The folder a profile owns (the data folder for the default profile)."""
    name = validate(name)
    return os.path.join(profiles_dir(), name) if name else paths.DATA


def names():
    """Existing named profiles, sorted; the default profile is not listed."""
    try:
        entries = sorted(os.listdir(profiles_dir()))
    except OSError:
        return []
    out = []
    for n in entries:
        if not os.path.isdir(os.path.join(profiles_dir(), n)):
            continue
        try:
            if validate(n):
                out.append(n)
        except ProfileError:
            pass                                  # not a profile this version can use
    return out


def find(name):
    """The existing profile matching name case-insensitively, or None."""
    name = normalize(name)
    if not name:
        return None
    for n in names():
        if n.casefold() == name.casefold():
            return n
    return None


def exists(name):
    return find(name) is not None


def _ini_of(source):
    """mkdxhook.ini of a profile name ('' = default)."""
    source = validate(source)
    return os.path.join(folder(source), "mkdxhook.ini") if source \
        else os.path.join(paths.GAME, "mkdxhook.ini")


def _saves_of(source):
    source = validate(source)
    base = folder(source) if source else paths.DATA
    return os.path.join(base, "saves")


def ensure(name):
    """Creates the profile's folders and seeds mkdxhook.ini from the default one.

    Called before opening the settings or starting the game, so an existing
    profile directory that was made by hand (or lost its ini) still works.
    """
    name = validate(name)
    if not name:
        return paths.INI
    root = folder(name)
    for d in (os.path.join(root, "saves", "F"), os.path.join(root, "saves", "G")):
        os.makedirs(d, exist_ok=True)
    ini = os.path.join(root, "mkdxhook.ini")
    if not os.path.exists(ini):
        seed = _ini_of("")
        if os.path.exists(seed):
            shutil.copy2(seed, ini)
        else:
            with open(ini, "w", encoding="utf-8") as f:
                f.write("; Arcade GDX - loader settings for this profile\n")
    return ini


def create(name, source=None, copy_saves=False, own_prefix=False):
    """Creates a profile, copying the settings (and optionally the saves) of source.

    source None or '' copies the default profile's settings. Returns the folder.
    """
    name = validate(name)
    if not name:
        raise ProfileError("the default profile always exists")
    other = find(name)
    if other:
        raise ProfileError(f"profile '{other}' already exists")
    source = validate(source)
    if source and not exists(source):
        raise ProfileError(f"profile '{source}' does not exist")
    root = folder(name)
    for d in (os.path.join(root, "saves", "F"), os.path.join(root, "saves", "G")):
        os.makedirs(d, exist_ok=True)
    ini = os.path.join(root, "mkdxhook.ini")
    src_ini = _ini_of(source)
    if os.path.exists(src_ini):
        shutil.copy2(src_ini, ini)
    else:
        with open(ini, "w", encoding="utf-8") as f:
            f.write("; Arcade GDX - loader settings for this profile\n")
    if copy_saves:
        for sub in ("F", "G"):
            src = os.path.join(_saves_of(source), sub)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(root, "saves", sub), dirs_exist_ok=True)
    if own_prefix:
        os.makedirs(os.path.join(root, "pfx"), exist_ok=True)
    return root


def duplicate(source, name, own_prefix=False):
    """Copies a profile's settings and saves into a new one (source '' = default)."""
    return create(name, source=source, copy_saves=True, own_prefix=own_prefix)


def rename(old, new):
    old, new = validate(old), validate(new)
    if not old:
        raise ProfileError("the default profile can't be renamed")
    if not new:
        raise ProfileError("'default' is the data folder: a profile can't be renamed to it")
    if not exists(old):
        raise ProfileError(f"profile '{old}' does not exist")
    if old == new or old.casefold() == new.casefold():
        return folder(old)                       # names are case-insensitive: nothing to move
    if find(new):
        raise ProfileError(f"profile '{find(new)}' already exists")
    os.rename(folder(old), folder(new))
    return folder(new)


def _has_files(root):
    for _dirpath, _dirnames, filenames in os.walk(root):
        if filenames:
            return True
    return False


def remove(name, force=False):
    """Deletes a profile folder (its saves and its own prefix, if any).

    Without force it refuses when the profile holds saves or a non-empty prefix;
    the settings file alone is not precious.
    """
    name = validate(name)
    if not name:
        raise ProfileError("the default profile can't be deleted")
    if not exists(name):
        raise ProfileError(f"profile '{name}' does not exist")
    root = folder(name)
    if not force:
        saves = os.path.join(root, "saves")
        pfx = os.path.join(root, "pfx")
        if _has_files(saves) or (os.path.isdir(pfx) and os.listdir(pfx)):
            raise ProfileError(f"profile '{name}' has saves or a Wine prefix: pass --force to delete them")
    shutil.rmtree(root)


def prefix_kind(name):
    """'own' when the profile has its own pfx folder, else 'shared'."""
    name = validate(name)
    if name and os.path.isdir(os.path.join(folder(name), "pfx")):
        return "own"
    return "shared"


def set_prefix(name, own, force=False):
    """Gives the profile its own pfx folder or takes it back (shared)."""
    name = validate(name)
    if not name:
        raise ProfileError("the default profile always uses the data folder's prefix")
    pfx = os.path.join(folder(name), "pfx")
    if own:
        os.makedirs(pfx, exist_ok=True)
    elif os.path.isdir(pfx):
        if os.listdir(pfx):
            if not force:
                raise ProfileError("this profile's prefix is not empty: pass --force to delete it")
            shutil.rmtree(pfx)
        else:
            os.rmdir(pfx)
    return prefix_kind(name)


def summary(name):
    """Counts and locations for the window and the CLI."""
    name = validate(name)
    root = folder(name)
    saves = 0
    for sub in ("F", "G"):
        for _dirpath, _dirnames, filenames in os.walk(os.path.join(root, "saves", sub)):
            saves += len(filenames)
    return {"name": name or RESERVED, "path": root,
            "ini": os.path.isfile(os.path.join(root, "mkdxhook.ini")),
            "saves": saves, "prefix": prefix_kind(name)}


# ------------------------------------------------------------------ command line
def _cmd_list(_args):
    active = paths.PROFILE
    rows = [summary("")] + [summary(n) for n in names()]
    for s in rows:
        mark = "*" if s["name"] == (active or RESERVED) else " "
        print(f"{mark} {s['name']:<16} prefix={s['prefix']:<6} saves={s['saves']:<4} {s['path']}")
    return 0


def _cmd_show(args):
    s = summary(args.name)
    for k in ("name", "path", "ini", "saves", "prefix"):
        print(f"{k}: {s[k]}")
    return 0


def _cmd_create(args):
    root = create(args.name, source=args.source, copy_saves=args.copy_saves,
                  own_prefix=args.own_prefix)
    print(f"profile '{normalize(args.name)}' created in {root}")
    return 0


def _cmd_duplicate(args):
    root = duplicate(args.source, args.name, own_prefix=args.own_prefix)
    print(f"profile '{normalize(args.name)}' created in {root}")
    return 0


def _cmd_rename(args):
    root = rename(args.old, args.new)
    print(f"profile renamed to '{normalize(args.new)}' ({root})")
    return 0


def _cmd_delete(args):
    name = find(args.name)
    remove(args.name, force=args.force)
    print(f"profile '{name}' deleted")
    return 0


def _cmd_prefix(args):
    kind = set_prefix(args.name, args.own, force=args.force)
    print(f"profile '{normalize(args.name)}' prefix: {kind}")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="run.py profiles",
                               description="Named game profiles: per-profile settings, saves and prefix.")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("list", help="profiles with their prefix kind and save count (* = active)")
    sp.set_defaults(fn=_cmd_list)

    sp = sub.add_parser("show", help="one profile's location and contents")
    sp.add_argument("name")
    sp.set_defaults(fn=_cmd_show)

    sp = sub.add_parser("create", help="a new profile")
    sp.add_argument("name")
    sp.add_argument("--from", dest="source", default=None, metavar="NAME",
                    help="copy this profile's settings (default: the default profile)")
    sp.add_argument("--copy-saves", action="store_true", help="also copy its F:/G: saves")
    sp.add_argument("--own-prefix", action="store_true", help="give it a separate Wine prefix")
    sp.set_defaults(fn=_cmd_create)

    sp = sub.add_parser("duplicate", help="copy a profile's settings and saves")
    sp.add_argument("source")
    sp.add_argument("name")
    sp.add_argument("--own-prefix", action="store_true")
    sp.set_defaults(fn=_cmd_duplicate)

    sp = sub.add_parser("rename", help="rename a profile")
    sp.add_argument("old")
    sp.add_argument("new")
    sp.set_defaults(fn=_cmd_rename)

    sp = sub.add_parser("delete", help="delete a profile, its saves and its own prefix")
    sp.add_argument("name")
    sp.add_argument("--force", action="store_true", help="delete even with saves/files")
    sp.set_defaults(fn=_cmd_delete)

    sp = sub.add_parser("prefix", help="use its own Wine prefix or the shared one")
    sp.add_argument("name")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--own", action="store_true")
    g.add_argument("--shared", dest="own", action="store_false")
    sp.add_argument("--force", action="store_true", help="delete a non-empty own prefix")
    sp.set_defaults(fn=_cmd_prefix)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except ProfileError as e:
        print(f"profiles: {e}", file=sys.stderr)
        return 1
