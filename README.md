# XactFlow

Multi-file [IEEE 1685-2022](https://standards.ieee.org/ieee/1685/10307/) IP-XACT linking and
checking, built on [`ipxact-compiler`](https://github.com/IP-XACT/ipxact-compiler).

`ipxact-compiler` reads one IP-XACT file into Python objects and can validate it against the
XSD. XactFlow works across files: it resolves a `Design` against a library of components, bus
definitions and abstraction definitions, and checks the result against the Semantic Consistency
Rules (SCRs) of the standard.

## Installation

```bash
pip install xactflow
```

Requires Python 3.9 or later. This README follows `main`: the plugin API it describes is newer
than the 0.3.0 release (see [Plugins](#plugins)).

For development, `requirements-dev.txt` installs `ipxact-compiler` from a sibling checkout
(`../ipxact-compiler`); change the path if needed:

```bash
pip install -r requirements-dev.txt -e .
```

## Command line

```bash
xactflow link design.xml [--lib DIR ...] [--lib-file FILE [FILE ...]] [--config designConfig.xml]
xactflow check file.xml
```

- `link` scans the `--lib` folders and reads the `--lib-file` files, resolves the design against
  them, prints the diagnostics, and exits with 1 if any is an error. `--lib-file` adds files
  without scanning a folder: it takes every argument up to the next option, so a build system's
  file list can follow it as is (`--lib-file a.xml b.xml`), and the design must come before it.
  Both options may be repeated and mixed.
- `check` runs the checks that need only one file, without a library.

Each installed plugin adds its own subcommand (see [Plugins](#plugins)). Both kinds work on one
`Library`, read from the `--lib` folders and `--lib-file` files:

- an exporter: `xactflow <exporter> file.xml --lib DIR [--config FILE] --output DIR` adds
  `file.xml` to the library as the target to export, links it first if it is a design, and
  passes the library to the exporter;
- an importer: `xactflow <importer> source --lib DIR --output DIR` adds what it reads to the
  library, then writes its IP-XACT XML to `--output` with the exporters the importer names in
  `default_exporters` (see [Plugins](#plugins)). `--then <exporter>` passes that same library to
  one more exporter afterwards, without an intermediate file:

```bash
xactflow sv module.sv --option metadata=module_ipxact.json --output out/
xactflow archidesc soc.py --lib ip/ --lib bus_definitions/ --then topgen --output out/
```

`--option KEY=VALUE` sets a plugin option; `--then-option KEY=VALUE` sets one for the `--then`
exporter. The exporters in `default_exporters` take no options, unless `--then` names one of
them: it then runs once, with the `--then-option` options. `--no-xml` skips them (`--then` still
runs); with neither, the importer writes nothing. If an exporter supports none of the importer's
documents, the command prints a one-line error naming both plugins and stops there. A
`default_exporters` exporter that is not installed is an error before anything is imported.

Since 0.5.0, an importer subcommand writes files by default, to the current directory if no
`--output` is given: pass `--no-xml` for the previous behaviour.

## Python

```python
import ipxact
from xactflow import Library, link

library = Library.scan("path/to/ip/library")
design = ipxact.parse_file("path/to/top_design.xml")
linked = link(design, library)    # optional: design_configuration=..., component=...

linked.instances          # dict[str, LinkedInstance], by instance name
linked.interconnections   # list[LinkedInterconnection], with the interfaces that resolved
linked.component          # the component containing the design, or None
linked.diagnostics        # list[Diagnostic]
```

A design's `hierInterface` and `externalPortReference` elements refer to the bus interfaces and
ports of the component containing it. `link()` uses the component given with `component=`, or
else the one component of the library with a view instantiating the design. With none, or
several, these references are not checked, and a warning says so.

Each `Diagnostic` has a `message`, a `severity` (`Severity.ERROR` or `Severity.WARNING`), a
`location` (a VLNV, a file, or a path such as `vendor:lib:top:1.0/conn0`), and, when it is an
Annex B rule, its `rule_id` and `rule_name`. `str(diagnostic)` gives the line the CLI prints:

```text
error: [SCR 2.4] interconnection 'conn0' connects ... (example.org:soc:top:1.0/conn0)
```

`Library` indexes documents by VLNV:

- `Library.scan(*folders, files=())` reads every IEEE 1685-2022 file under the folders, then
  each of `files`. A missing folder or file raises an error; files of another IP-XACT version, a
  folder with no 1685-2022 file, or one of `files` that is not a 1685-2022 document, give a
  warning in `library.diagnostics`.
- `library.add_file(path)` adds one file, with the same checks.
- `library.add(document, path=None, replace=False, target=False)` adds a document that only
  exists in memory, e.g. an importer's result. `path` only records where it came from.
- `library.documents(kind=None)` returns every document, or those of one type, e.g.
  `library.documents(ipxact.Component)`.
- `library.targets(kind=None)` returns only the documents added with `target=True`: the ones
  an exporter writes, as opposed to those it only looks up.
- `library.get(vlnv)` returns the document with that VLNV, or None; `get_component`,
  `get_design`, `get_bus_definition`, `get_abstraction_definition` and
  `get_design_configuration` also return None for a document of another type.

A duplicate VLNV is reported as an SCR 1.1 error, unless `replace=True`, and a file whose
document element is not one of the nine IP-XACT document types as an SCR 1.10 error. Abstractor,
generatorChain, typeDefinitions and catalog files are legal but not read yet: they give a warning.

## Expression evaluation

IP-XACT values such as `addressOffset`, `size` or a parameter value are expressions, kept as
text by `ipxact-compiler`. `xactflow.evaluate()` computes them, following the expression
language of IEEE 1685-2022 Annex E (a subset of SystemVerilog):

```python
from xactflow import evaluate, parameter_resolver

evaluate("2 + 3 * 4")                                       # 14
evaluate("{3{1'b1}}")                                       # 7
evaluate("WIDTH - 1", resolve_parameter=lambda name: "8")   # 7

resolve = parameter_resolver(component.parameters)          # by parameterId
evaluate(register.size, resolve_parameter=resolve)          # an ipxact.Expression
```

- A referenced parameter is cast to its `type` and `sign`: a `byte` with value `200` is `-56`.
- A value outside its `minimum`/`maximum` raises `ExpressionError`, naming the parameter, or
  the `name=` given to `evaluate()`.
- Supported: integral and real values, all non-string operators (with reductions, `->`,
  `<->`, `inside`), casts, concatenation, replication, streaming, bit and part selects,
  `'0`/`'1`, escaped identifiers, `$clog2` and the real math functions (`$ln`, `$pow`, ...).
- Not supported, because `evaluate()` returns one number: strings and `$sformatf`, array
  parameters, and the `$ipxact_*` functions, whose value depends on the design environment.
- Arithmetic works on plain values, without SystemVerilog's context-dependent width rules:
  `4'hF + 4'h1` is `16`.
- Numbers use SystemVerilog syntax only: write `'h1F`, not `0x1F`.

## Semantic Consistency Rules (SCR)

Annex B of the standard defines 281 SCRs in 15 tables. All are registered in `xactflow.SCR`,
one module per table, with their id, name and text as written in the standard (without its
"See also" references). 72 have a check today: SCR 1.1, 1.2, 1.4, 1.5, 1.9 to 1.12, 1.42, 2.1 to
2.10, 2.12, 2.13, 2.15, 2.17 to 2.19, 3.6, 4.1 to 4.6, 5.1 to 5.4, 5.14, 5.17 to 5.19, 5.21,
5.28, 6.1 to 6.9, 6.12 to 6.16, 6.18 to 6.20, 6.22 to 6.26, 6.28, 6.33, 6.50, 6.56 to 6.59 and
13.5.
The others are placeholders that report nothing.

```python
from xactflow import SCR

len(SCR.all_rules())                                # 281
[r.id for r in SCR.all_rules() if r.implemented]    # the 72 rules with a check
```

`SCR.run_single_doc_checks(document)` and `SCR.run_post_config_checks(linked)` can be called on
their own, e.g. by an exporter to check the IP-XACT it writes.

## Plugins

Plugins live in their own packages and are found through
[entry points](https://packaging.python.org/en/latest/specifications/entry-points/):

- an `xactflow.Importer` (group `xactflow.importers`) reads a non-IP-XACT source and adds
  the IP-XACT documents it describes to a `Library`, with `target=True`. `import_` writes no
  file; its class attribute `default_exporters`, used by the CLI only, names the exporters
  (entry point names, run in order) that write those documents as IP-XACT XML. It is empty by
  default.
- an `xactflow.Exporter` (group `xactflow.exporters`) writes an output from the targets of a
  `Library`: RTL, documentation, IP-XACT XML... It looks up anything else it needs in the
  library, e.g. with `link(design, library)`. Each exporter says which targets it supports and
  raises `TypeError` when the library has none.

```python
class MyImporter(Importer):
    name = "mine"
    default_exporters = ("component",)

    def import_(self, source_path, library, **options):
        library.add(build_component(source_path), target=True)


class MyExporter(Exporter):
    name = "mine"

    def export(self, library, output_dir, **options):
        designs = list(library.targets(ipxact.Design))
        if not designs:
            raise TypeError("'mine' needs an ipxact.Design target")
        for design in designs:
            write_rtl(link(design, library), output_dir)
```

```toml
[project.entry-points."xactflow.importers"]
sv = "xactflow_sv:SVImporter"

[project.entry-points."xactflow.exporters"]
component = "xactflow_component:ComponentExporter"
```

The entry point name is the subcommand.

A plugin that fails to load is skipped with a warning; the others keep working.

| Package | Kind | Subcommand | Does |
|---|---|---|---|
| [XactFlow-sv](https://github.com/IP-XACT/XactFlow-sv) | importer | `sv` | SystemVerilog module + metadata → `ipxact.Component` |
| [XactFlow-archidesc](https://github.com/IP-XACT/XactFlow-archidesc) | importer | `archidesc` | architecture description → `ipxact.Design` |
| [XactFlow-component](https://github.com/IP-XACT/XactFlow-component) | exporter | `component` | `ipxact.Component` → component XML |
| [XactFlow-design](https://github.com/IP-XACT/XactFlow-design) | exporter | `design` | `ipxact.Design` → design XML |

The plugins above were written for the previous API, where `import_` returned an object and
`export` took one; they need a release for this one.

## Limitations and plans

- **249 of the 281 SCRs have no check yet.** Next: the single-file rules, and the
  overlap/alignment rules, which can now use `evaluate()`.
- **Monitor connections are not checked.** `link()` resolves them, but a broken reference is
  dropped without a message.
- **One level of hierarchy.** `link()` checks a design against its instances and the
  component containing it, but does not go into the designs of its instances.

## License

LGPL-3.0. See [LICENSE](LICENSE).
