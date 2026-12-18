"""IEEE 1685-2022 Annex B, Table B.5: Configurable elements (28 rules, SCR 5.1-5.28).

SCR 5.3, 5.4 and 5.28 are implemented, exercised by link.resolver; SCR 5.1, 5.2, 5.14 and 5.17 to
5.19 and 5.21 by Library on each document. Every other rule in this table is registered via stub() so it is
tracked and discoverable through SCR.all_rules(), with no check logic yet.
"""

from __future__ import annotations

import dataclasses
import re
from collections import deque
from functools import lru_cache
from typing import TYPE_CHECKING, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import ipxact
import pyslang
import pyslang.syntax

from ..diagnostics import Diagnostic, Severity
from ..expressions import _KEYWORDS, ExpressionError, _Token, _tokenize, evaluate, parameter_resolver
from .registry import rule, stub

if TYPE_CHECKING:
    from ..link.model import LinkedDesign


def _parameter_ids(component: ipxact.Component) -> Tuple[Set[str], Set[str]]:
    """The parameterIds in a component: those of its configurable elements that a
    componentInstance may reference (SCR 5.3), and those inside a componentInstantiation or
    designConfigurationInstantiation, which it may not. In the 2022 schema only parameters carry a
    parameterId and a resolve (commonStructures.xsd, parameter.att), so every parameter of the
    component counts, wherever it is: bus interfaces, memory maps, registers, ports..."""
    reachable: Set[str] = set()
    excluded: Set[str] = set()
    stack = [(component, False)]
    while stack:
        node, inside = stack.pop()
        if isinstance(node, (ipxact.ComponentInstantiation, ipxact.DesignConfigurationInstantiation)):
            inside = True
        if isinstance(node, ipxact.Parameter) and node.parameter_id:
            (excluded if inside else reachable).add(node.parameter_id)
        if dataclasses.is_dataclass(node) and not isinstance(node, type):
            stack.extend((getattr(node, field.name), inside) for field in dataclasses.fields(node))
        elif isinstance(node, (list, tuple)):
            stack.extend((item, inside) for item in node)
        elif isinstance(node, dict):
            stack.extend((item, inside) for item in node.values())
    return reachable, excluded - reachable


def _walk(node: object, path: Tuple[object, ...] = ()) -> Iterator[Tuple[object, Tuple[object, ...]]]:
    """Every model object under node, depth first, each with the objects above it (path)."""
    yield node, path
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        for field in dataclasses.fields(node):
            yield from _walk(getattr(node, field.name), path + (node,))
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item, path)
    elif isinstance(node, dict):
        for item in node.values():
            yield from _walk(item, path)


_STRING_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')
# The key of an assignment pattern's default item, '{default: 0}: a keyword, not a reference.
_DEFAULT_KEY = re.compile(r"\bdefault\s*:(?!:)")
# Keywords an expression can hold besides those the evaluator knows: data types of casts such as
# logic'(x) and string'(x), and type(x).
_REFERENCE_KEYWORDS = _KEYWORDS | {
    "chandle", "const", "event", "integer", "logic", "realtime", "reg", "string", "time", "type", "void",
}


def _is_pattern_key(tokens: Sequence[_Token], i: int) -> bool:
    """Whether the identifier tokens[i] is followed by a single ':', as the key of an item."""
    colon = tokens[i + 1]
    after = tokens[i + 2] if i + 2 < len(tokens) else None
    return colon.text == ":" and not (after is not None and after.text == ":" and after.pos == colon.pos + 1)


def _identifiers(expression: str) -> Set[str]:
    """The names an expression refers to: its identifiers, without keywords, string literals and
    the keys of assignment pattern items, '{AddrWidth: 32}: a struct member key names a member,
    not a parameter (an array index key that names a parameter is missed with it). An expression
    that does not tokenize refers to nothing here; the expression rules report it."""
    try:
        text = _DEFAULT_KEY.sub(" ", _STRING_LITERAL.sub(" ", expression))
        # an array literal '{a, b} refers to what its items refer to
        patterns = {match.start() + 1 for match in re.finditer(r"'\{", text)}
        tokens = _tokenize(text.replace("'{", " {"))
    except ExpressionError:
        return set()
    names: Set[str] = set()
    opened: List[bool] = []  # the open brackets; True for the '{ of an assignment pattern
    item_start = False  # whether tokens[i] starts an item of an assignment pattern
    i = 0
    while i < len(tokens):
        token = tokens[i]
        starts_item = item_start
        item_start = False
        if token.text in ("(", "[", "{"):
            opened.append(token.text == "{" and token.pos in patterns)
            item_start = opened[-1]
        elif token.text in (")", "]", "}"):
            if opened:
                opened.pop()
        elif token.text == ",":
            item_start = bool(opened) and opened[-1]
        if token.kind == "IDENT" and starts_item and _is_pattern_key(tokens, i):
            i += 1
            continue
        if token.kind == "IDENT" and token.text not in _REFERENCE_KEYWORDS:
            name = token.text
            # a scoped name, pkg::NAME, is one reference
            while (
                i + 3 < len(tokens)
                and tokens[i + 1].text == ":"
                and tokens[i + 2].text == ":"
                and tokens[i + 2].pos == tokens[i + 1].pos + 1
                and tokens[i + 3].kind == "IDENT"
            ):
                name += "::" + tokens[i + 3].text
                i += 3
            names.add(name)
        i += 1
    return names


def _document_parameter_ids(document: object) -> Set[str]:
    return {
        node.parameter_id
        for node, _ in _walk(document)
        if isinstance(node, ipxact.Parameter) and node.parameter_id
    }


def _owner_text(path: Tuple[object, ...]) -> str:
    """The innermost named element above an expression, for a message."""
    for node in reversed(path):
        name = getattr(node, "name", None) or getattr(node, "instance_name", None)
        if isinstance(name, str):
            return f"{type(node).__name__} '{name}'"
    return "the document"


def _expressions(node: object) -> Iterator[Tuple[ipxact.Expression, str]]:
    """Every expression under node, with the element holding it for messages. A tiedValue of
    'open' or 'default' is a keyword, not an expression to check."""
    for item, path in _walk(node):
        if not isinstance(item, ipxact.Expression):
            continue
        holder = path[-1] if path else None
        if item.value.strip() in ("open", "default") and getattr(holder, "tied_value", None) is item:
            continue
        yield item, _owner_text(path)


def _type_valued(document: object) -> Set[int]:
    """The ids of the expressions that may hold a SystemVerilog data type instead (SCR 5.17): the
    value of a moduleParameter or typeParameter with dataType="type" and that of the parameter
    whose parameterId such a value names, as XactFlow-sv writes a type parameter; and in a design
    each configurableElementValue of a componentInstance, since the design alone does not tell
    whether it sets a type parameter."""
    allowed: Set[int] = set()
    type_ids: Set[str] = set()
    parameters: List[ipxact.Parameter] = []
    for node, _ in _walk(document):
        if isinstance(node, ipxact.ModuleParameter) and node.data_type == "type":
            allowed.add(id(node.value))
            type_ids.add(node.value.value.strip())
        elif isinstance(node, ipxact.Parameter):
            parameters.append(node)
        elif isinstance(node, ipxact.ComponentInstance):
            allowed.update(id(value) for value in node.component_ref.config_element_values.values())
    allowed.update(id(parameter.value) for parameter in parameters if parameter.parameter_id in type_ids)
    return allowed


@lru_cache(maxsize=None)
def _is_data_type(text: str) -> bool:
    """Whether text is one SystemVerilog data type, parsed by pyslang as a type parameter's
    default; a ';' or a directive would let it be more than that."""
    if ";" in text or "`" in text:
        return False
    tree = pyslang.syntax.SyntaxTree.fromText(f"module m #(parameter type T = {text}) (); endmodule")
    return not tree.diagnostics


@lru_cache(maxsize=None)
def _syntax_error(text: str) -> Optional[str]:
    """Why text is not one SystemVerilog expression, parsed by pyslang; None when it is. The
    whole text has to be the expression: '1;' is not."""
    tree = pyslang.syntax.SyntaxTree.fromText(text)
    root = tree.root
    if not isinstance(root, pyslang.syntax.ExpressionSyntax) or str(root).strip() != text.strip():
        return "it does not parse as one expression"
    for diagnostic in tree.diagnostics:
        return str(pyslang.DiagnosticEngine(tree.sourceManager).formatMessage(diagnostic))
    return None


@rule(
    id="SCR 5.1",
    table="B.5",
    name="expressionFieldValue",
    single_doc_check=True,
    post_config=False,
    description=(
        "The value of a field that allows expressions shall be an expression and shall "
        "reference only parameters in the document using their parameterId."
    ),
)
def _check_expression_field_value(_document: object) -> Iterator[Diagnostic]:
    """Checked by SCR 5.17 (the value is a SystemVerilog expression) and SCR 5.18 (each name in
    it is the parameterId of a parameter in the document)."""
    return iter(())


def _split_items(text: str) -> List[str]:
    """The comma-separated items of text, split only outside brackets and string literals."""
    items, depth, start, in_string, i = [], 0, 0, False, 0
    while i < len(text):
        char = text[i]
        if in_string:
            if char == "\\":
                i += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "({[":
            depth += 1
        elif char in ")}]":
            depth -= 1
        elif char == "," and depth == 0:
            items.append(text[start:i].strip())
            start = i + 1
        i += 1
    items.append(text[start:].strip())
    return [] if items == [""] else items


# The key of an assignment pattern item: default:, an index or a member name, not pkg::NAME.
_PATTERN_KEY = re.compile(r"^(?:default|\w+)\s*:(?!:)")
# A replication item, 4{0}: something other than an array literal before a brace.
_REPLICATION = re.compile(r"^[^'{][^{]*\{")


def _array_size_mismatch(
    value: str, sizes: Sequence[Optional[int]], level: int = 0
) -> Optional[Tuple[int, int, int]]:
    """The first level of the array literal value, '{...}, whose number of items differs from
    sizes[level], as (level, counted from 1, number of items, size); None when they match or
    cannot be told apart (see _check_array_parameters_fully_initialized)."""
    value = value.strip()
    if level >= len(sizes) or not (value.startswith("'{") and value.endswith("}")):
        return None
    items = _split_items(value[2:-1])
    if any(_PATTERN_KEY.match(item) or _REPLICATION.match(item) for item in items):
        return None
    expected = sizes[level]
    if expected is not None and len(items) != expected:
        return level + 1, len(items), expected
    for item in items:
        mismatch = _array_size_mismatch(item, sizes, level + 1)
        if mismatch is not None:
            return mismatch
    return None


@rule(
    id="SCR 5.2",
    table="B.5",
    name="parameterIdRequired",
    single_doc_check=True,
    post_config=False,
    description="An parameterId attribute is required in any element with a resolve attribute value of user or generated.",
)
def _check_parameter_id_required(document: object) -> Iterator[Diagnostic]:
    """In the 2022 schema only parameters (moduleParameters and typeParameters included) carry a
    resolve attribute (commonStructures.xsd, parameter.att)."""
    vlnv = getattr(document, "vlnv", None)
    for node, _ in _walk(document):
        if not isinstance(node, ipxact.Parameter) or node.parameter_id:
            continue
        if node.resolve not in ("user", "generated"):
            continue
        yield Diagnostic(
            message=f"parameter '{node.name}' has resolve=\"{node.resolve}\" but no parameterId",
            severity=Severity.ERROR,
            location=f"{vlnv}/{node.name}",
            rule_id="SCR 5.2",
            rule_name="parameterIdRequired",
        )


@rule(
    id="SCR 5.3",
    table="B.5",
    name="componentInstanceConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within componentInstance elements shall reference "
        "only configurable elements that exist in the component referenced by the enclosing "
        "componentInstance element, excluding those in a componentInstantiation or "
        "designConfigurationInstantiation. The value of the referenceId attribute of the "
        "configurableElementValue element shall match the value of the parameterId attribute "
        "of some configurable element of the component."
    ),
)
def _check_component_instance_references(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    for instance in linked.instances.values():
        values = instance.source.component_ref.config_element_values
        if not values:
            continue
        reachable, excluded = _parameter_ids(instance.component)
        for reference_id in values:
            if reference_id in reachable:
                continue
            reason = (
                "it is the parameterId of a parameter in a componentInstantiation or "
                "designConfigurationInstantiation, which a viewConfiguration sets"
                if reference_id in excluded
                else "no configurable element of the component has that parameterId"
            )
            yield Diagnostic(
                message=(
                    f"configurableElementValue '{reference_id}' of component instance "
                    f"'{instance.instance_name}' does not reference a configurable element of "
                    f"component {instance.component_vlnv}: {reason}"
                ),
                severity=Severity.ERROR,
                location=f"{linked.vlnv}/{instance.instance_name}",
                rule_id="SCR 5.3",
                rule_name="componentInstanceConfigurableElementReferences",
            )


@rule(
    id="SCR 5.4",
    table="B.5",
    name="configElementRefCondition",
    single_doc_check=False,
    post_config=False,
    description="configurableElementValue elements shall reference only configurable elements.",
)
def _check_references_configurable_elements(_linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked by SCR 5.3 for the configurableElementValues of component instances, the only
    ones the flows using XactFlow write; the other places a configurableElementValue can be have
    a rule of their own (SCR 5.8 to 5.11, 5.23 to 5.25 and 5.27)."""
    return iter(())


stub(
    id="SCR 5.5",
    table="B.5",
    name="configurableElementMin",
    single_doc_check=False,
    post_config=False,
    description=(
        "If a configurableElementValue element references an element with a type attribute "
        "that does not specify a string and contains a minimum attribute, the value of the "
        "configurableElementValue element shall be greater or equal to the specified value of "
        "the minimum attribute."
    ),
)

stub(
    id="SCR 5.6",
    table="B.5",
    name="configurableElementMax",
    single_doc_check=False,
    post_config=False,
    description=(
        "If a configurableElementValue element references an element with a type attribute "
        "that does not specify a string and contains a maximum attribute, the value of the "
        "configurableElementValue subelement shall be less than or equal to the specified "
        "value of the maximum attribute."
    ),
)

stub(
    id="SCR 5.7",
    table="B.5",
    name="ConfigElementChoiceExists",
    single_doc_check=False,
    post_config=False,
    description=(
        "If a configurableElementValue element references an element with a choiceRef "
        "attribute, the value for configurableElementValue subelement shall be one of the "
        "values listed in the choice element referenced by the choiceRef attribute."
    ),
)

stub(
    id="SCR 5.8",
    table="B.5",
    name="designConfigurationInstantiationConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within designConfigurationInstantiation elements "
        "shall reference only configurable elements that exist in the designConfiguration "
        "referenced by the enclosing designConfigurationInstantiation element; the value of "
        "the parameterId attribute of the configurableElementValue element shall match the "
        "value of the parameterId attribute of some configurable element of the design "
        "configuration."
    ),
)

stub(
    id="SCR 5.9",
    table="B.5",
    name="viewConfigurationConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within viewConfiguration elements shall reference "
        "only configurable elements that exist in the componentInstantiation or "
        "designConfigurationInstantiation referenced in the component view referenced by the "
        "enclosing view element; the value of the referenceId attribute of the "
        "configurableElementValue element shall match the value of the parameterId attribute "
        "of some configurable element of the component."
    ),
)

stub(
    id="SCR 5.10",
    table="B.5",
    name="generatorChainConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within generatorChainConfiguration elements in "
        "design configuration documents elements shall reference only configurable elements "
        "that exist in the generator chain referenced by the generatorChainRef element."
    ),
)

stub(
    id="SCR 5.11",
    table="B.5",
    name="abstractorConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within interconnectionConfiguration elements "
        "shall reference only configurable elements that exist in the abstractor referenced "
        "by the enclosing abstractorRef element."
    ),
)

stub(
    id="SCR 5.12",
    table="B.5",
    name="parameterImplicitCast",
    single_doc_check=False,
    post_config=False,
    description=(
        "A parameter’s value or a configurable element’s value shall be implicitly converter "
        "to the type and length specified by the type attribute and the vectors and arrays "
        "elements, respectively, resulting in an error when the value cannot be cast to the "
        "specified type., e.g., string to any other types and any other types to string."
    ),
)

stub(
    id="SCR 5.13",
    table="B.5",
    name="expressionsMinMax",
    single_doc_check=True,
    post_config=False,
    description="Expressions are bound by the values specified by the minimum and maximum attributes.",
)

@rule(
    id="SCR 5.14",
    table="B.5",
    name="componentInstantiationParameterReferences",
    single_doc_check=True,
    post_config=False,
    description="Parameters inside a componentInstantiation cannot be referenced by expressions outside that componentInstantiation.",
)
def _check_component_instantiation_parameter_references(document: object) -> Iterator[Diagnostic]:
    """Every expression of the component counts, those of another componentInstantiation
    included. A name is a reference when it is an identifier of the expression (_identifiers)."""
    if not isinstance(document, ipxact.Component) or document.model is None:
        return
    # parameterId -> the componentInstantiations holding a parameter with it: two instantiations
    # (one per language, say) may each have their own
    owners: Dict[str, List[ipxact.ComponentInstantiation]] = {}
    for instantiation in document.model.component_instantiations:
        for node, _ in _walk(instantiation):
            if isinstance(node, ipxact.Parameter) and node.parameter_id:
                holders = owners.setdefault(node.parameter_id, [])
                if not any(holder is instantiation for holder in holders):
                    holders.append(instantiation)
    if not owners:
        return
    for node, path in _walk(document):
        if not isinstance(node, ipxact.Expression):
            continue
        holder = next((p for p in reversed(path) if isinstance(p, ipxact.ComponentInstantiation)), None)
        for name in sorted(_identifiers(node.value)):
            holders = owners.get(name, [])
            if not holders or any(owner is holder for owner in holders):
                continue
            where = f"componentInstantiation '{holder.name}'" if holder is not None else "the component"
            whose = " and ".join(f"'{owner.name}'" for owner in holders)
            plural = "s" if len(holders) > 1 else ""
            yield Diagnostic(
                message=(
                    f"expression '{node.value}' in {where} refers to parameter '{name}' of "
                    f"componentInstantiation{plural} {whose}"
                ),
                severity=Severity.ERROR,
                location=f"{document.vlnv}/{holders[0].name}",
                rule_id="SCR 5.14",
                rule_name="componentInstantiationParameterReferences",
            )


stub(
    id="SCR 5.15",
    table="B.5",
    name="designConfigurationInstantiationParameterReferences",
    single_doc_check=True,
    post_config=False,
    description="Parameters inside a designConfigurationInstantiation cannot be referenced by expressions outside that designConfigurationInstantiation.",
)

stub(
    id="SCR 5.16",
    table="B.5",
    name="parameterInitializations",
    single_doc_check=True,
    post_config=False,
    description="The value of a parameter shall resolve to its indicated type.",
)

@rule(
    id="SCR 5.17",
    table="B.5",
    name="expressionSyntax",
    single_doc_check=True,
    post_config=False,
    description="Expressions shall follow the SystemVerilog syntax.",
)
def _check_expression_syntax(document: object) -> Iterator[Diagnostic]:
    """Checked with pyslang for every expression of the document (_expressions), each parsed on
    its own: a name in it need not exist for the syntax to be right (SCR 5.18). Where a type
    parameter's value can be (_type_valued), a SystemVerilog data type is accepted too."""
    vlnv = getattr(document, "vlnv", None)
    type_valued = _type_valued(document)
    for expression, owner in _expressions(document):
        error = _syntax_error(expression.value)
        if error is None:
            continue
        what = "SystemVerilog"
        if id(expression) in type_valued:
            if _is_data_type(expression.value):
                continue
            what = "a SystemVerilog expression or data type"
        yield Diagnostic(
            message=f"expression '{expression.value}' in {owner} is not {what}: {error}",
            severity=Severity.ERROR,
            location=str(vlnv),
            rule_id="SCR 5.17",
            rule_name="expressionSyntax",
        )


@rule(
    id="SCR 5.18",
    table="B.5",
    name="expressionIDsExist",
    single_doc_check=True,
    post_config=False,
    description="Any ID used in an expression shall reference an existing parameterID.",
)
def _check_expression_ids_exist(document: object) -> Iterator[Diagnostic]:
    """An expression may refer to the parameters of its own document, by parameterId (E.3.7).
    The values 'open' and 'default' of a tiedValue are not references. An expression that is not
    SystemVerilog is SCR 5.17's to report. Where a type parameter's value can be (_type_valued),
    a value that is also a data type is not checked: a type name and a reference look the same."""
    parameter_ids = _document_parameter_ids(document)
    vlnv = getattr(document, "vlnv", None)
    type_valued = _type_valued(document)
    for expression, owner in _expressions(document):
        if _syntax_error(expression.value) is not None:
            continue
        if id(expression) in type_valued and _is_data_type(expression.value):
            continue
        for name in sorted(_identifiers(expression.value) - parameter_ids):
            yield Diagnostic(
                message=(
                    f"expression '{expression.value}' in {owner} refers to '{name}', which is not "
                    f"the parameterId of a parameter in the document"
                ),
                severity=Severity.ERROR,
                location=str(vlnv),
                rule_id="SCR 5.18",
                rule_name="expressionIDsExist",
            )


def _loop_groups(depends: Dict[str, List[str]]) -> List[Set[str]]:
    """The groups of parameterIds that refer to one another in a loop: each strongly connected
    component of the references (Tarjan, without recursion) that has more than one parameterId,
    or one that refers to itself."""
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    stack: List[str] = []
    on_stack: Set[str] = set()
    groups: List[Set[str]] = []
    for root in sorted(depends):
        if root in index:
            continue
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(depends[root]))]
        while work:
            node, children = work[-1]
            child = next(children, None)
            if child is not None:
                if child not in index:
                    index[child] = low[child] = len(index)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(depends[child])))
                elif child in on_stack:
                    low[node] = min(low[node], index[child])
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] != index[node]:
                continue
            group: Set[str] = set()
            while True:
                member = stack.pop()
                on_stack.discard(member)
                group.add(member)
                if member == node:
                    break
            if len(group) > 1 or node in depends[node]:
                groups.append(group)
    return groups


def _shortest_loop(start: str, group: Set[str], depends: Dict[str, List[str]]) -> List[str]:
    """A shortest loop from start back to start through the parameterIds of its group."""
    previous: Dict[str, str] = {}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for child in depends[node]:
            if child == start:
                loop = [node]
                while loop[-1] != start:
                    loop.append(previous[loop[-1]])
                return loop[::-1] + [start]
            if child in group and child not in previous:
                previous[child] = node
                queue.append(child)
    raise AssertionError("a loop group has a loop through each of its parameterIds")


@rule(
    id="SCR 5.19",
    table="B.5",
    name="expressionNonCircular",
    single_doc_check=True,
    post_config=False,
    description="Evaluation of an expression shall not lead to circular referencing.",
)
def _check_expressions_not_circular(document: object) -> Iterator[Diagnostic]:
    """A parameter depends on the parameters its value and its vector and array bounds refer to.
    Each group of parameters that refer to one another in a loop is reported once, with a shortest
    loop from its smallest parameterId; groups in the order of those parameterIds."""
    parameters = {
        node.parameter_id: node
        for node, _ in _walk(document)
        if isinstance(node, ipxact.Parameter) and node.parameter_id
    }
    depends = {
        parameter_id: sorted(
            {name for expression, _ in _expressions(parameter) for name in _identifiers(expression.value)}
            & parameters.keys()
        )
        for parameter_id, parameter in parameters.items()
    }
    vlnv = getattr(document, "vlnv", None)
    for group in sorted(_loop_groups(depends), key=min):
        start = min(group)
        loop = _shortest_loop(start, group, depends)
        yield Diagnostic(
            message=f"parameter references are circular: {' -> '.join(loop)}",
            severity=Severity.ERROR,
            location=f"{vlnv}/{parameters[start].name}",
            rule_id="SCR 5.19",
            rule_name="expressionNonCircular",
        )


stub(
    id="SCR 5.20",
    table="B.5",
    name="vectorDeclaration",
    single_doc_check=True,
    post_config=False,
    description="Vectors shall be specified only on parameters with a type of bit.",
)

@rule(
    id="SCR 5.21",
    table="B.5",
    name="arrayDeclaration",
    single_doc_check=True,
    post_config=False,
    description=(
        "Array parameters shall be fully initialized; it shall be an error if the size of the "
        "array as determined by the default value differs from the size the array specified "
        "by the arrays elements."
    ),
)
def _check_array_parameters_fully_initialized(document: object) -> Iterator[Diagnostic]:
    """Checked for a parameter whose value is an array literal, '{...}, at each level the literal
    has, against the size of the arrays element of that level, worked out with the document's
    parameters. Not checked: a value that is not an array literal (a reference to another array
    parameter, for instance), a level with keyed items ('{default: 0}, '{0: a}) or a replication
    ('{4{0}}), and an arrays element whose bounds do not evaluate."""
    parameters = [node for node, _ in _walk(document) if isinstance(node, ipxact.Parameter)]
    resolve = parameter_resolver(parameters)
    vlnv = getattr(document, "vlnv", None)
    for parameter in parameters:
        if not parameter.arrays:
            continue
        sizes: List[Optional[int]] = []
        for bound in parameter.arrays:
            try:
                left, right = evaluate(bound.left, resolve), evaluate(bound.right, resolve)
            except ExpressionError:
                sizes.append(None)
                continue
            sizes.append(abs(int(left) - int(right)) + 1)
        mismatch = _array_size_mismatch(parameter.value.value, sizes)
        if mismatch is None:
            continue
        level, found, expected = mismatch
        yield Diagnostic(
            message=(
                f"parameter '{parameter.name}' has the value {parameter.value.value!r}, whose "
                f"dimension {level} has {found} items, but its arrays element gives that "
                f"dimension {expected}"
            ),
            severity=Severity.ERROR,
            location=f"{vlnv}/{parameter.name}",
            rule_id="SCR 5.21",
            rule_name="arrayDeclaration",
        )


stub(
    id="SCR 5.22",
    table="B.5",
    name="arrayConfiguration",
    single_doc_check=True,
    post_config=False,
    description=(
        "Arrays shall be fully overridden when configured; it shall be an error if the size "
        "of the array resulting from the values specified in the configurable element "
        "differs from the size of the array specified by the arrays elements."
    ),
)

stub(
    id="SCR 5.23",
    table="B.5",
    name="designInstantiationConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within designInstantiation elements in component "
        "documents elements shall reference only configurable elements that exist in the "
        "design referenced by the enclosing designInstantiation element."
    ),
)

stub(
    id="SCR 5.24",
    table="B.5",
    name="busTypeConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within busType elements shall reference only "
        "configurable elements that exist in the bus definition referenced by the enclosing "
        "busType element."
    ),
)

stub(
    id="SCR 5.25",
    table="B.5",
    name="abstractionTypeConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within abstractionType elements shall reference "
        "only configurable elements that exist in the abstraction definition referenced by "
        "the enclosing abstractionType element."
    ),
)

stub(
    id="SCR 5.26",
    table="B.5",
    name="assertionValidity",
    single_doc_check=False,
    post_config=True,
    description="The value of an assertion shall evaluate to true.",
)

stub(
    id="SCR 5.27",
    table="B.5",
    name="typeDefinitionsRefConfigurableElementReferences",
    single_doc_check=False,
    post_config=False,
    description=(
        "configurableElementValue elements within typeDefinitionsRef elements shall "
        "reference only configurable elements that exist in the typeDefinitions referenced "
        "by the enclosing typeDefinitionsRef element."
    ),
)

@rule(
    id="SCR 5.28",
    table="B.5",
    name="noRefIdToImmediate",
    single_doc_check=False,
    post_config=False,
    description="configurableElementValue attribute referenceId shall not reference configurable elements with a resolve attribute value of immediate.",
)
def _check_no_reference_to_immediate(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked for the configurableElementValues of the design's component instances, the only
    ones the flows using XactFlow write. A referenceId naming no parameter is SCR 5.3's to
    report."""
    for instance in linked.instances.values():
        values = instance.source.component_ref.config_element_values
        if not values:
            continue
        parameters = {
            node.parameter_id: node
            for node, _ in _walk(instance.component)
            if isinstance(node, ipxact.Parameter) and node.parameter_id
        }
        for reference_id in values:
            parameter = parameters.get(reference_id)
            if parameter is None or parameter.resolve != "immediate":
                continue
            yield Diagnostic(
                message=(
                    f"configurableElementValue '{reference_id}' of component instance "
                    f"'{instance.instance_name}' references parameter '{parameter.name}' of component "
                    f"{instance.component_vlnv}, whose resolve is immediate"
                ),
                severity=Severity.ERROR,
                location=f"{linked.vlnv}/{instance.instance_name}",
                rule_id="SCR 5.28",
                rule_name="noRefIdToImmediate",
            )
