"""The ``trading-agent`` command: setup, undo, export, import, catalog build, scan, doctor, mobile.

``main`` never lets a traceback reach the user. Ctrl-C, end of input and a closed pipe each print one plain
line; any other failure prints one plain line with the exception TYPE only (its text could hold a secret).
Exit codes: 0 done, 1 error or stopped, 2 usage or not available in this build, 130 Ctrl-C.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from trading_agent import paths

STOPPED_NEUTRAL = "Stopped."
STOPPED = "Setup stopped. Run `trading-agent setup` again to continue where you left off."
NOT_IN_BUILD = "The setup files for the agent are not in this build yet."
SOURCE_NOT_DURABLE = ("Note: this install has no permanent source folder, so `hermes profile update` will need "
                      "the profile's source set by hand first. docs/UPDATING.md has the one line to change.")
NOT_A_DISTRIBUTION = "That folder does not look like a Hermes distribution: it has no distribution.yaml."
UNEXPECTED = ("Something unexpected went wrong ({kind}). Run the command again; "
              "`trading-agent undo` removes anything setup created.")
UNEXPECTED_PLAIN = "Something unexpected went wrong ({kind}). Run the command again."
RESUME_CONFLICT = ("A saved setup for {old} is already writing its profile. Run `trading-agent setup` "
                   "without --profile to continue it, or `trading-agent undo` first.")
RESUME_CONFLICT_ANON = ("A saved setup is already writing its profile. Run `trading-agent setup` "
                        "without --profile to continue it, or `trading-agent undo` first.")
NO_RECEIPT_ANY = "I found no setup receipt, so there is nothing to undo."
NO_RECEIPT_ONE = "I found no setup receipt for {name}, so there is nothing to undo."
BAD_NAME = "That is not a valid profile name."
BAD_RECEIPT = "The setup receipt for {name} could not be read, so I removed nothing."
WHICH = "More than one setup receipt exists. Which profile should I undo?"
UNDO_PLAN = ("This deletes the whole profile {name}: its memories, chats, skills and every key in its .env, "
             "and the {name} command Hermes added, if any.{env}\n"
             "Nothing else is touched apart from the setup receipt.")
UNDO_ENV = " The keys setup put in that .env: {names}."
UNDO_CONFIRM = "Remove it?"
UNDO_NO = "Nothing was removed."
UNDO_DONE = "Removed the profile {name} and its setup receipt."
UNDO_NOTHING = ("I did not remove anything: this profile is not one this tool created, "
                "or it is already gone.")
UNDO_FAILED = "I could not remove everything: {report}"
NO_RECEIPT_EXPORT = "I found no setup receipt. Name the profile to export with --profile NAME."
WHICH_EXPORT = "More than one setup receipt exists. Which profile should I export?"
EXPORT_DONE = "Exported {name} to {path}"
EXPORT_KEYS = "After importing it, add these keys again: {names}."
IMPORT_FAILED = "The import did not finish: {report}"
MOBILE_NEXT = "Optional next step: to use this agent from your phone, run `trading-agent mobile`."
HERMES_GONE = "Hermes is not installed or did not answer, so nothing was done."


# ---------------------------------------------------------------- subcommands
# Heavy modules are imported inside the commands, so a Ctrl-C during startup is still caught by ``main``.

def _platform():
    from trading_agent.platform import LinuxPlatform
    return LinuxPlatform()


def _detectors(platform):
    from trading_agent.wizard.flow import default_detectors
    return default_detectors(platform)


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _valid_name(name: str) -> bool:
    from trading_agent.profile.hermes_cli import validate_profile_name
    try:
        validate_profile_name(name)
    except ValueError:
        return False
    return True


def _cmd_setup(args: argparse.Namespace) -> int:
    from trading_agent.catalog.snapshot import load_catalog
    from trading_agent.libraries import load_libraries
    from trading_agent.profile.hermes_cli import HermesCli
    from trading_agent.secrets import choose_store
    from trading_agent.wizard.flow import Deps, ResumeConflict, run_wizard
    from trading_agent.wizard.io import ConsoleIO
    if args.profile is not None and not _valid_name(args.profile):
        _err(BAD_NAME)
        return 2
    if args.distribution:
        dist = Path(args.distribution)
        if not (dist.is_dir() and (dist / "distribution.yaml").is_file()):
            _err(NOT_A_DISTRIBUTION)
            return 2
    else:
        dist = paths.distribution_dir()
        if dist is None or not (dist / "distribution.yaml").is_file():
            _err(NOT_IN_BUILD)
            return 2
        if not paths.source_is_durable(dist):
            print(SOURCE_NOT_DURABLE)
    platform = _platform()
    deps = Deps(
        platform=platform, hermes=HermesCli(platform), detectors=_detectors(platform),
        catalog=load_catalog(), libraries=load_libraries(),
        store_factory=lambda profile_dir: choose_store(platform, profile_dir), source_dir=dist,
        profile_name=args.profile)
    try:
        receipt = run_wizard(ConsoleIO(), deps)
    except ResumeConflict as conflict:
        _err(RESUME_CONFLICT.format(old=conflict.old) if conflict.old else RESUME_CONFLICT_ANON)
        return 2
    if receipt is None:
        return 1
    print(MOBILE_NEXT)          # a pointer only: nothing is asked and nothing is run
    return 0


def _pick_profile(args: argparse.Namespace, platform, io, none_msg: str = NO_RECEIPT_ANY,
                  which: str = WHICH) -> str | None:
    from trading_agent.profile.receipt import Receipt
    from trading_agent.wizard.io import Option
    if args.profile:
        return args.profile
    names = [n for n in Receipt.list_receipts(platform) if _valid_name(n)]
    if not names:
        _err(none_msg)
        return None
    if len(names) == 1:
        return names[0]
    return io.choose(which, [Option(n, n) for n in names])


def _cmd_undo(args: argparse.Namespace) -> int:
    from trading_agent.profile.hermes_cli import HermesCli
    from trading_agent.profile.receipt import Receipt, ReceiptError
    from trading_agent.profile.writer import WriteError, rollback
    from trading_agent.secrets import choose_store
    from trading_agent.wizard.io import ConsoleIO
    platform = _platform()
    io = ConsoleIO()
    if args.profile and not _valid_name(args.profile):
        _err(BAD_NAME)
        return 2
    name = _pick_profile(args, platform, io)
    if name is None:
        return 1
    try:
        if Receipt.path(platform, name).is_symlink():
            raise ReceiptError("symlink")       # a link could point at another profile's receipt
        receipt = Receipt.load(platform, name)
    except (ReceiptError, OSError):
        _err(BAD_RECEIPT.format(name=name))
        return 1
    if receipt is None:
        _err(NO_RECEIPT_ONE.format(name=name))
        return 1
    # What is confirmed must be what is removed: the file's own claim has to match its name and be valid.
    if receipt.profile_name != name or not _valid_name(receipt.profile_name):
        _err(BAD_RECEIPT.format(name=name))
        return 1
    env = UNDO_ENV.format(names=", ".join(_safe(n) for n in receipt.env_names_written)) \
        if receipt.env_names_written else ""
    print(UNDO_PLAN.format(name=name, env=env))
    if not io.confirm(UNDO_CONFIRM, default=False):
        print(UNDO_NO)
        return 0
    try:
        acted = rollback(receipt, hermes=HermesCli(platform),
                         store_factory=lambda profile_dir: choose_store(platform, profile_dir))
    except WriteError as exc:
        _err(UNDO_FAILED.format(report=_safe(exc.report)))
        return 1
    if acted:
        print(UNDO_DONE.format(name=name))
        return 0
    _err(UNDO_NOTHING)
    return 1


def _printable(text: object) -> str:
    """A path or report for one line: control and other unprintable characters become ``?`` (no length cap)."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def _cmd_export(args: argparse.Namespace) -> int:
    import time
    from trading_agent import bundle as B
    from trading_agent.profile.hermes_cli import HermesCli, HermesUnavailable
    from trading_agent.profile.receipt import Receipt, ReceiptError
    from trading_agent.wizard.io import ConsoleIO
    if args.profile and not _valid_name(args.profile):
        _err(BAD_NAME)
        return 2
    platform = _platform()
    console = ConsoleIO()
    name = _pick_profile(args, platform, console, NO_RECEIPT_EXPORT, WHICH_EXPORT)
    if name is None:
        return 1
    try:
        receipt = None if Receipt.path(platform, name).is_symlink() else Receipt.load(platform, name)
    except (ReceiptError, OSError):
        receipt = None                      # metadata only: a broken receipt does not stop an export
    if receipt is not None and receipt.profile_name != name:
        receipt = None
    files = args.files is not None
    out = args.files if files else (args.output or Path.cwd() / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.tgz")
    try:
        path, manifest = B.export(name, out, hermes=HermesCli(platform), receipt=receipt, files=files, io=console)
    except B.ExportCancelled as exc:
        print(str(exc))                     # the user said No: not an error
        return 0
    except B.BundleError as exc:
        _err(str(exc))
        return 1
    except HermesUnavailable:
        _err(HERMES_GONE)
        return 1
    print(EXPORT_DONE.format(name=name, path=_printable(path)))
    for line in B.summary_lines(manifest):
        print(line)
    if manifest.env_names_needed:
        print(EXPORT_KEYS.format(names=", ".join(manifest.env_names_needed)))
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    from trading_agent import bundle as B
    from trading_agent.profile.hermes_cli import HermesCli, HermesUnavailable
    from trading_agent.profile.writer import WriteError
    from trading_agent.secrets import choose_store, redact_patterns
    from trading_agent.wizard.io import ConsoleIO
    if args.name is not None and not _valid_name(args.name):
        _err(BAD_NAME)
        return 2
    platform = _platform()
    try:
        B.import_bundle(Path(args.bundle), hermes=HermesCli(platform), name=args.name, io=ConsoleIO(),
                        store_factory=lambda profile_dir: choose_store(platform, profile_dir))
    except B.BundleError as exc:
        _err(str(exc))
        return 1
    except HermesUnavailable:
        _err(HERMES_GONE)
        return 1
    except WriteError as exc:
        _err(IMPORT_FAILED.format(report=_printable(redact_patterns(exc.report))))
        return 1
    return 0


def _cmd_catalog_build(args: argparse.Namespace) -> int:
    from trading_agent.catalog import generate
    argv = ["--catalog-root", str(args.catalog_root), "--out", str(args.out)]
    if args.overlay:
        argv += ["--overlay", str(args.overlay)]
    return generate.main(argv)


def _safe(text: object) -> str:
    """Printable ASCII, credential shapes masked, capped: a scan line carries names, never anything value-like."""
    cleaned = "".join(c if " " <= c <= "~" else "?" for c in str(text))
    from trading_agent.secrets import redact_patterns
    return redact_patterns(cleaned)[:120]


def _cmd_scan(args: argparse.Namespace) -> int:
    platform = _platform()
    det = _detectors(platform)
    findings = [*det.env(), *det.mcp_files(True), *det.ai_clis(), *det.ports()]
    rows = [{"id": _safe(f.id), "kind": f.kind, "state": f.state, "names": [_safe(n) for n in f.names]}
            for f in findings]
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for r in rows:
            print(f"{r['id']} | {r['kind']} | {r['state']} | {', '.join(r['names'])}")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    """Read-only checks. Exit 1 if any check FAILs, else 0 (warnings included)."""
    from trading_agent import doctor
    if args.profile is not None and not _valid_name(args.profile):
        _err(BAD_NAME)
        return 2
    checks = doctor.run_checks(_platform(), args.profile)
    print(doctor.render(checks))
    return doctor.exit_code(checks)


def _cmd_mobile(args: argparse.Namespace) -> int:
    """Pair the phone app by handing over to ``hermes pair``. Starts nothing unless Hermes is reachable."""
    from trading_agent import mobile
    return mobile.run(_platform(), mobile.Options(
        ttl=args.ttl, no_relay=args.no_relay, no_qr=args.no_qr, register_code=args.register_code))


# ---------------------------------------------------------------- parser

def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="trading-agent",
        description="Set up a Hermes trading agent in its own new profile. Nothing is required and "
                    "nothing outside that profile is changed.")
    sub = ap.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("setup", help="run the setup wizard", description="Run the setup wizard.")
    p.add_argument("--profile", help="name for the new profile (default: the wizard asks, suggesting trader)")
    p.add_argument("--distribution", metavar="DIR", help="use this distribution directory (development)")
    p.set_defaults(func=_cmd_setup)

    p = sub.add_parser("undo", help="remove what setup created",
                       description="Remove the profile setup created, using its saved receipt.")
    p.add_argument("--profile", help="profile to remove (default: the only one with a receipt)")
    p.set_defaults(func=_cmd_undo)

    p = sub.add_parser("export", help="save a profile to one bundle file (no keys)",
                       description="Save a profile's memories, SOUL.md, config.yaml and skills to one bundle "
                                   "file, or to a readable folder. Keys and sign-ins are never included. "
                                   "The bundle is not encrypted.")
    p.add_argument("--profile", help="profile to export (default: the only one with a setup receipt)")
    where = p.add_mutually_exclusive_group()
    where.add_argument("-o", "--output", metavar="FILE", type=Path,
                       help="bundle file to write (must not exist yet)")
    where.add_argument("--files", metavar="DIR", type=Path,
                       help="write a readable folder instead (must be new or empty)")
    p.set_defaults(func=_cmd_export)

    p = sub.add_parser("import", help="create a new profile from a bundle file",
                       description="Create a new profile from a bundle file. Never overwrites a profile; "
                                   "asks for each key by name.")
    p.add_argument("bundle", metavar="BUNDLE", help="the bundle file")
    p.add_argument("--name", help="name for the new profile (default: the name in the bundle)")
    p.set_defaults(func=_cmd_import)

    p = sub.add_parser("catalog", help="catalog tools", description="Catalog tools.")
    csub = p.add_subparsers(dest="catalog_command", required=True, metavar="ACTION")
    b = csub.add_parser("build", help="build the catalog snapshot from a catalog checkout",
                        description="Build the catalog snapshot JSON from a catalog checkout.")
    b.add_argument("--catalog-root", required=True, type=Path, help="the catalog checkout")
    b.add_argument("--out", required=True, type=Path, help="file to write")
    b.add_argument("--overlay", type=Path, default=None, help="overlay JSON (default: the packaged one)")
    b.set_defaults(func=_cmd_catalog_build)

    p = sub.add_parser("scan", help="list what setup could find (names only)",
                       description="List what setup could find on this machine. Prints names only, never values.")
    p.add_argument("--json", action="store_true", help="print JSON")
    p.set_defaults(func=_cmd_scan)

    p = sub.add_parser("doctor", help="check Hermes, the profile, .env permissions, MCP config and disk",
                       description="Read-only health checks. Each prints PASS, WARN or FAIL, with the exact "
                                   "command to fix anything that is not PASS. Writes nothing, uses no network. "
                                   "Exits 1 if any check fails.")
    p.add_argument("--profile", help="profile to check (default: every profile with a setup receipt)")
    p.set_defaults(func=_cmd_doctor)

    from trading_agent.mobile import TTL_CHOICES
    p = sub.add_parser("mobile", help="pair the Hermes-Relay phone app with this computer's Hermes",
                       description="Pair the Hermes-Relay phone app (on Google Play) by running `hermes pair`, "
                                   "which prints a QR code to scan. First checks that Hermes is installed and "
                                   "that its chat API or relay is running; if not, prints how to start them "
                                   "and makes no pairing code. Writes no file.")
    p.add_argument("--ttl", choices=TTL_CHOICES, help="how long the phone stays paired (default: hermes pair's, 30d)")
    p.add_argument("--no-qr", action="store_true", help="print the connection details as text, no QR code")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--no-relay", action="store_true",
                     help="pair for chat only, when the relay is not running")
    how.add_argument("--register-code", metavar="CODE",
                     help="cannot scan: register the six-character code the phone shows instead")
    p.set_defaults(func=_cmd_mobile)
    return ap


def _quiet_stdout() -> None:
    """After a closed pipe, point stdout at /dev/null so the interpreter's exit flush stays silent."""
    try:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass


def main(argv: Sequence[str] | None = None) -> int:
    command: str | None = None
    try:
        try:
            args = _parser().parse_args(argv)
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 1
        command = args.command
        return args.func(args)
    except KeyboardInterrupt:
        print(STOPPED if command in (None, "setup") else STOPPED_NEUTRAL, file=sys.stderr)
        return 130
    except EOFError:
        print(STOPPED if command in (None, "setup") else STOPPED_NEUTRAL, file=sys.stderr)
        return 1
    except BrokenPipeError:
        _quiet_stdout()
        return 1
    except Exception as exc:  # noqa: BLE001 - the type name only: str(exc) could hold a secret
        template = UNEXPECTED if command == "setup" else UNEXPECTED_PLAIN
        print(template.format(kind=type(exc).__name__), file=sys.stderr)
        return 1
