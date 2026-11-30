from __future__ import annotations

import argparse
import sys
import warnings
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Type

import ipxact

from . import SCR
from .diagnostics import Diagnostic, Severity
from .link import link
from .exporter import Exporter, discover_exporters
from .importer import Importer, discover_importers
from .library import Library

_BUILTIN_COMMANDS = {"link", "check"}


def _print_diagnostics(diagnostics: List[Diagnostic]) -> None:
    for diagnostic in diagnostics:
        print(str(diagnostic), file=sys.stderr)


def _has_errors(diagnostics: List[Diagnostic]) -> bool:
    return any(diagnostic.severity is Severity.ERROR for diagnostic in diagnostics)


def _parse_option(value: str) -> Tuple[str, str]:
    if "=" not in value:
        raise argparse.ArgumentTypeError(f"expected KEY=VALUE, got {value!r}")
    key, _, val = value.partition("=")
    return key, val


def _dedupe_diagnostics(diagnostics: List[Diagnostic]) -> List[Diagnostic]:
    # library.diagnostics and linked.diagnostics can both contain single-doc SCR checks for
    # a same design, since Library.scan and link() each run single-doc checks independently.
    # Diagnostic is a frozen dataclass, so exact-duplicate findings can be collapsed by value
    # while preserving first-seen order.
    seen: set = set()
    deduped = []
    for diagnostic in diagnostics:
        if diagnostic in seen:
            continue
        seen.add(diagnostic)
        deduped.append(diagnostic)
    return deduped


def _link_from_args(args: argparse.Namespace):
    library = Library.scan(*args.lib, files=args.lib_file)
    design = ipxact.parse_file(args.design)
    design_configuration = ipxact.parse_file(args.config) if args.config else None
    linked = link(design, library, design_configuration)
    diagnostics = _dedupe_diagnostics(library.diagnostics + linked.diagnostics)
    return linked, diagnostics


def _cmd_link(args: argparse.Namespace) -> int:
    linked, diagnostics = _link_from_args(args)
    _print_diagnostics(diagnostics)
    if _has_errors(diagnostics):
        return 1
    print(
        f"linked '{linked.vlnv}' with no errors "
        f"({len(linked.instances)} instances, {len(linked.interconnections)} interconnections)"
    )
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    document = ipxact.parse_file(args.file)
    diagnostics = SCR.run_single_doc_checks(document)
    _print_diagnostics(diagnostics)
    if _has_errors(diagnostics):
        return 1
    print(f"no single-document SCR violations found in {args.file}")
    return 0


def _describe_targets(library: Library) -> str:
    """e.g. "Component 'a:b:c:1.0', Design 'a:b:top:1.0'"."""
    return ", ".join(f"{type(document).__name__} '{document.vlnv}'" for document in library.targets())


def _export(
    exporter_name: str,
    exporter_class: Type[Exporter],
    library: Library,
    output: str,
    options: Dict[str, str],
    what: str,
) -> bool:
    """Run one exporter on the library, printing a one-line message naming the exporter and
    `what` it was exporting if it fails. Exporter.export()'s documented convention is to signal
    that the library holds no target it supports with a plain TypeError (see exporter.py), which
    gets the precise "cannot export" message below; a non-compliant exporter raising something
    else still gets a contextualized message rather than main()'s bare "error: ..." fallback.
    """
    try:
        exporter_class().export(library, Path(output), **options)
    except TypeError as exc:
        print(f"'{exporter_name}' cannot export {what} ({_describe_targets(library)}): {exc}", file=sys.stderr)
        return False
    except Exception as exc:
        print(
            f"'{exporter_name}' failed while exporting {what} ({_describe_targets(library)}): {exc}",
            file=sys.stderr,
        )
        return False
    return True


def _cmd_run_exporter(args: argparse.Namespace) -> int:
    library = Library.scan(*args.lib, files=args.lib_file)
    added = library.add_file(args.file, target=True)
    if args.config:
        added &= library.add_file(args.config, target=True)
    diagnostics = list(library.diagnostics)
    # A design is linked first, so a broken one is reported here rather than half-exported.
    configuration = next(library.targets(ipxact.DesignConfiguration), None)
    for design in library.targets(ipxact.Design):
        diagnostics += link(design, library, configuration).diagnostics
    diagnostics = _dedupe_diagnostics(diagnostics)
    _print_diagnostics(diagnostics)
    if not added:
        print("not exporting: an input file could not be added to the library", file=sys.stderr)
        return 1
    if _has_errors(diagnostics):
        print("not exporting: the library or the link reported errors", file=sys.stderr)
        return 1

    options = dict(args.option or [])
    if not _export(args.command, args.exporter_class, library, args.output, options, f"'{args.file}'"):
        return 1
    print(f"exported {_describe_targets(library)} via '{args.command}' to {args.output}")
    return 0


def _cmd_run_importer(args: argparse.Namespace) -> int:
    if args.then_option and not args.then:
        print("--then-option requires --then to also be given", file=sys.stderr)
        return 1

    # The importer only adds documents to the library; writing its IP-XACT XML is left to the
    # exporters it names in default_exporters, so import_() stays free of file output for Python
    # callers. --then runs after them, once, even if it is also one of them.
    exporter_names = [] if args.no_xml else list(args.importer_class.default_exporters)
    if args.then and args.then not in exporter_names:
        exporter_names.append(args.then)
    # Default exporters come from the importer, not from argparse's choices=, so one may not be
    # installed; resolving them all before import_() fails fast instead of after a long import.
    exporter_classes: Dict[str, Type[Exporter]] = {}
    for name in exporter_names:
        if name not in args.available_exporters:
            print(f"'{args.command}' writes its output with '{name}', which is not installed", file=sys.stderr)
            return 1
        exporter_classes[name] = args.available_exporters[name]

    # The importer adds its documents to the library read from --lib and --lib-file, and the
    # exporters get that same library, in the same process: no serialization, no intermediate
    # file, and an exporter can look up what the importer's documents refer to.
    library = Library.scan(*args.lib, files=args.lib_file)
    options = dict(args.option or [])
    args.importer_class().import_(Path(args.source), library, **options)
    _print_diagnostics(library.diagnostics)
    if _has_errors(library.diagnostics):
        if exporter_names:
            print("not exporting: the library reported errors", file=sys.stderr)
        return 1
    if next(library.targets(), None) is None:
        print(f"'{args.command}' added no target document to the library", file=sys.stderr)
        return 1

    if not exporter_names:
        print(f"imported '{args.source}' via '{args.command}': {_describe_targets(library)}")
        return 0

    # Only --then's exporter takes options: a default exporter is run as the importer's own
    # output step, with nothing for the user to set unless they also name it with --then.
    then_options = dict(args.then_option or [])
    for name, exporter_class in exporter_classes.items():
        exporter_options = then_options if name == args.then else {}
        if not _export(
            name, exporter_class, library, args.output, exporter_options, f"the output of '{args.command}'"
        ):
            return 1

    exported_via = ", ".join(f"'{name}'" for name in exporter_classes)
    print(f"imported '{args.source}' via '{args.command}' and exported via {exported_via} to {args.output}")
    return 0


def _add_lib_arguments(parser: argparse.ArgumentParser, purpose: str = "") -> None:
    """--lib and --lib-file, both read by Library.scan into the one library a subcommand uses.
    purpose, if given, says who looks the library's documents up.
    """
    parser.add_argument(
        "--lib",
        action="append",
        default=[],
        metavar="DIR",
        help=f"directory to scan for IP-XACT files{purpose}; may be given multiple times",
    )
    # extend + nargs="+" so a build system's file list can be passed as is after one --lib-file.
    # It takes every argument up to the next option, so a positional argument goes before it.
    parser.add_argument(
        "--lib-file",
        action="extend",
        nargs="+",
        default=[],
        metavar="FILE",
        help=(
            f"IP-XACT files{purpose}, read without scanning a directory, e.g. a build system's "
            "file list; may be given multiple times"
        ),
    )


def _add_builtin_subparsers(subparsers: "argparse._SubParsersAction") -> None:
    link_parser = subparsers.add_parser(
        "link", help="resolve a design against a library and report SCR diagnostics"
    )
    link_parser.add_argument("design", help="path to the top-level design XML file")
    _add_lib_arguments(link_parser)
    link_parser.add_argument(
        "--config", default=None, metavar="FILE", help="path to the matching designConfiguration XML file"
    )
    link_parser.set_defaults(func=_cmd_link)

    check_parser = subparsers.add_parser(
        "check", help="run single-document SCR checks on one IP-XACT file, no library needed"
    )
    check_parser.add_argument("file", help="path to an IP-XACT XML file")
    check_parser.set_defaults(func=_cmd_check)


def _add_exporter_subparser(
    subparsers: "argparse._SubParsersAction", name: str, exporter_class: Type[Exporter]
) -> None:
    parser = subparsers.add_parser(
        name, help=f"run the '{name}' exporter on an IP-XACT file, linking it first if it is a design"
    )
    parser.add_argument("file", help="path to the IP-XACT file to export, e.g. a top-level design")
    _add_lib_arguments(parser)
    parser.add_argument(
        "--config", default=None, metavar="FILE", help="path to the matching designConfiguration XML file"
    )
    parser.add_argument("--output", default=".", metavar="DIR", help="output directory for the exporter")
    parser.add_argument(
        "--option", action="append", type=_parse_option, metavar="KEY=VALUE",
        help="an exporter-specific option, may be given multiple times",
    )
    parser.set_defaults(func=_cmd_run_exporter, exporter_class=exporter_class)


def _add_importer_subparser(
    subparsers: "argparse._SubParsersAction",
    name: str,
    importer_class: Type[Importer],
    available_exporters: Dict[str, Type[Exporter]],
) -> None:
    parser = subparsers.add_parser(name, help=f"run the '{name}' importer on a non-IP-XACT source file")
    parser.add_argument("source", help="path to the source file to import")
    _add_lib_arguments(parser, " the importer and its exporters can look up")
    parser.add_argument(
        "--option", action="append", type=_parse_option, metavar="KEY=VALUE",
        help="an importer-specific option, may be given multiple times",
    )
    default_exporters = ", ".join(importer_class.default_exporters) or "none"
    parser.add_argument(
        "--no-xml",
        action="store_true",
        help=(
            f"do not run the exporters that write this importer's IP-XACT XML ({default_exporters}); "
            "--then still runs"
        ),
    )
    parser.add_argument(
        "--then",
        default=None,
        choices=sorted(available_exporters),
        metavar="EXPORTER",
        help=(
            "an installed exporter's registered name, run after the IP-XACT XML exporters on the "
            "library this importer added to, in the same process, no intermediate file involved; "
            "if it is one of those exporters, it runs once, with --then-option"
        ),
    )
    parser.add_argument(
        "--output",
        default=".",
        metavar="DIR",
        help="output directory for every exporter this command runs, the IP-XACT XML ones and --then's",
    )
    parser.add_argument(
        "--then-option", action="append", type=_parse_option, metavar="KEY=VALUE",
        help="an option for --then's exporter, separate from --option; may be given multiple times",
    )
    parser.set_defaults(
        func=_cmd_run_importer, importer_class=importer_class, available_exporters=available_exporters
    )


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI. Every installed exporter or importer becomes its own top-level subcommand,
    so a plugin package is usable the moment it's installed with no separate registration step.
    Link and check are XactFlow's own built-in subcommands, not plugins.
    """
    parser = argparse.ArgumentParser(
        prog="xactflow",
        description="Multi-file IP-XACT linking and semantic consistency checking.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    _add_builtin_subparsers(subparsers)

    with warnings.catch_warnings(record=True) as discovery_warnings:
        exporters = discover_exporters()
        importers = discover_importers()
    for warning in discovery_warnings:
        print(f"warning: {warning.message}", file=sys.stderr)

    registered_names = set(_BUILTIN_COMMANDS)
    registered_exporters: Dict[str, Type[Exporter]] = {}
    for name, exporter_class in sorted(exporters.items()):
        if name in registered_names:
            print(
                f"warning: exporter '{name}' conflicts with an existing xactflow subcommand, skipping",
                file=sys.stderr,
            )
            continue
        _add_exporter_subparser(subparsers, name, exporter_class)
        registered_names.add(name)
        registered_exporters[name] = exporter_class

    for name, importer_class in sorted(importers.items()):
        if name in registered_names:
            print(
                f"warning: importer '{name}' conflicts with an existing xactflow subcommand, skipping",
                file=sys.stderr,
            )
            continue
        # registered_exporters (not the raw discover_exporters() result) so --then only ever
        # offers exporters that actually made it onto the CLI as their own subcommand.
        _add_importer_subparser(subparsers, name, importer_class, registered_exporters)
        registered_names.add(name)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        parser = _build_parser()
        args = parser.parse_args(argv)
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
