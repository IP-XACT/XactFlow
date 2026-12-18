"""IEEE 1685-2022 Annex B, Table B.6: Ports (59 rules, SCR 6.1-6.59).

SCR 6.1 to 6.9, 6.12 to 6.16, 6.19, 6.20, 6.22, 6.24, 6.25, 6.33, 6.50 and 6.56, exercised by
link.resolver, and SCR 6.18, 6.20, 6.23, 6.26, 6.28 and 6.57 to 6.59, checked on each document,
are implemented. Every other rule in this table is registered via stub() so it is tracked and
discoverable through SCR.all_rules(), with no check logic yet.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import prod
from itertools import combinations, product
from typing import TYPE_CHECKING, Dict, FrozenSet, Iterator, List, Optional, Sequence, Tuple, Union

import ipxact

from ..diagnostics import Diagnostic, Severity
from ..expressions import ExpressionError, evaluate, parameter_resolver
from .registry import rule, stub

if TYPE_CHECKING:
    from ..link.model import LinkedDesign, LinkedInterconnection


@dataclass
class _ConnectedPort:
    """The (sub)port at one end of a connection: exactly one of wire, structured and transactional
    is set."""

    label: str
    external: bool  # a port of the component containing the design, which exports an inner port
    wire: Optional[ipxact.WirePort]
    structured: Optional[ipxact.StructuredPort]
    transactional: Optional[ipxact.TransactionalPort]
    arrays: List[ipxact.ArrayBound]
    # The partSelect applied to the (sub)port; None selects all of it. selection_known is False
    # when the reference selects in a way the width rules do not follow, e.g. on a subPort that
    # is not the last one (see SCR 6.56).
    part_select: Optional[ipxact.PartSelect]
    selection_known: bool
    parameters: List[ipxact.Parameter]  # what its expressions may reference, with configured values


@dataclass
class _Connection:
    """Two (sub)ports connected together, by an adHocConnection or through an interconnection."""

    a: _ConnectedPort
    b: _ConnectedPort
    how: str  # e.g. "adHocConnection 'c0'"
    through: str  # e.g. " through logical port 'DATA'", or ""
    location: str


def _configured_parameters(linked: "LinkedDesign", instance_name: Optional[str]) -> List[ipxact.Parameter]:
    """The parameters of the component of instance_name, or of the component containing the design
    if None, with the values the instance's configurableElementValues give them: Annex B (B.2)
    uses "the configured values (not the XML element values)". A configured value is an expression
    in the design's scope, so it is evaluated there, and kept as written if it does not evaluate.
    The component containing the design is configured one level up, so its own values are used.
    """
    if instance_name is None:
        return list(linked.component.parameters) if linked.component is not None else []
    instance = linked.instances[instance_name]
    outer = list(linked.design.parameters) + (list(linked.component.parameters) if linked.component else [])
    return _configure(instance.component.parameters, instance.source.component_ref.config_element_values, outer)


def _connected_port(
    component_parameters: List[ipxact.Parameter],
    port: ipxact.Port,
    sub_port_refs: Sequence[ipxact.SubPortReference],
    part_select: Optional[ipxact.PartSelect],
    instance_name: Optional[str],
) -> Optional[_ConnectedPort]:
    """The (sub)port that `port` and its subPortReference path name, or None if the path does not
    resolve, which is left to the rules about references. instance_name is None for a port of the
    component containing the design.

    A partSelect applies to the last (sub)port of the path (SCR 6.56): the reference's own, or that
    of the last subPortReference, but not both.
    """
    wire, structured, arrays = port.wire, port.structured, port.arrays
    path = [port.name]
    selection_known = True
    for i, reference in enumerate(sub_port_refs):
        sub_port = next(
            (s for s in (structured.sub_ports if structured else []) if s.name == reference.sub_port_ref), None
        )
        if sub_port is None:
            return None
        wire, structured, arrays = sub_port.wire, sub_port.structured, sub_port.arrays
        path.append(sub_port.name)
        if reference.part_select is not None:
            if i < len(sub_port_refs) - 1 or part_select is not None:
                selection_known = False
            part_select = reference.part_select
    owner = "external port " if instance_name is None else f"{instance_name}/"
    return _ConnectedPort(
        f"{owner}{'.'.join(path)}",
        instance_name is None,
        wire,
        structured,
        port.transactional if not sub_port_refs else None,
        arrays,
        part_select,
        selection_known,
        component_parameters + list(port.parameters),
    )


def _ports_by_name(component: Optional[ipxact.Component]) -> Dict[str, ipxact.Port]:
    if component is None or component.model is None:
        return {}
    return {port.name: port for port in component.model.ports}


def _interconnection_ends(
    linked: "LinkedDesign", interconnection: "LinkedInterconnection"
) -> List[Tuple[Optional[str], ipxact.BusInterface, ipxact.Component]]:
    """(instance name, bus interface, component) of each end; None for a hierInterface."""
    ends: List[Tuple[Optional[str], ipxact.BusInterface, ipxact.Component]] = [
        (e.instance.instance_name, e.bus_interface, e.instance.component) for e in interconnection.endpoints
    ]
    if linked.component is not None:
        ends += [(None, h.bus_interface, linked.component) for h in interconnection.hier_interfaces]
    return ends


def _mapped_ports(
    linked: "LinkedDesign", instance_name: Optional[str], component: ipxact.Component, port_maps: List[ipxact.PortMap]
) -> Dict[str, List[_ConnectedPort]]:
    """The (sub)ports each logical port is mapped to, keyed by logical port name. An informative
    port map makes no connection (6.7.3.2 d), so it is left out.
    """
    ports = _ports_by_name(component)
    parameters = _configured_parameters(linked, instance_name)
    mapped: Dict[str, List[_ConnectedPort]] = {}
    for port_map in port_maps:
        if port_map.is_informative or port_map.physical_port is None:
            continue
        port = ports.get(port_map.physical_port)
        connected = (
            _connected_port(parameters, port, port_map.sub_port_refs, port_map.part_select, instance_name)
            if port
            else None
        )
        if connected is not None:
            mapped.setdefault(port_map.logical_port, []).append(connected)
    return mapped


def _ad_hoc_ports(linked: "LinkedDesign") -> Iterator[Tuple[ipxact.AdHocConnection, List[_ConnectedPort]]]:
    """Each adHocConnection with the (sub)ports it references. A reference that does not resolve
    is left out."""
    for ad_hoc in linked.design.ad_hoc_connections:
        ports = [
            _connected_port(
                _configured_parameters(linked, r.instance.instance_name),
                r.port,
                r.source.sub_port_refs,
                r.source.part_select,
                r.instance.instance_name,
            )
            for r in linked.ad_hoc_connections.get(ad_hoc.name, [])
        ]
        if linked.component is not None:
            ports += [
                _connected_port(
                    _configured_parameters(linked, None), r.port, r.source.sub_port_refs, r.source.part_select, None
                )
                for r in linked.ad_hoc_external_ports.get(ad_hoc.name, [])
            ]
        yield ad_hoc, [port for port in ports if port is not None]


def _connections(linked: "LinkedDesign") -> Iterator[_Connection]:
    """Every two (sub)ports connected together. All the (sub)ports of an adHocConnection are,
    unless it has a tiedValue: then each port is tied to that value on its own (7.5.2 b), e.g. the
    11-bit and 1-bit ports Accellera's Leon2 example ties to 0 in one connection. Through an
    interconnection, following 7.5.5 Rule A, a (sub)port mapped to a logical port is
    connected to the (sub)port the other interface maps to that same logical port. Only port maps
    of abstractionTypes referencing the same abstraction definition are compared, so as not to
    pair logical ports of unrelated abstractions. A reference that does not resolve is left out.
    """
    for ad_hoc, ports in _ad_hoc_ports(linked):
        if ad_hoc.tied_value is not None:
            continue
        for a, b in combinations(ports, 2):
            yield _Connection(a, b, f"adHocConnection '{ad_hoc.name}'", "", f"{linked.vlnv}/{ad_hoc.name}")

    for interconnection in linked.interconnections:
        seen = set()
        ends = _interconnection_ends(linked, interconnection)
        for (instance_a, bus_interface_a, component_a), (instance_b, bus_interface_b, component_b) in combinations(
            ends, 2
        ):
            for abstraction_a, abstraction_b in product(
                bus_interface_a.abstraction_types, bus_interface_b.abstraction_types
            ):
                if abstraction_a.abstraction_ref.vlnv != abstraction_b.abstraction_ref.vlnv:
                    continue
                mapped_b = _mapped_ports(linked, instance_b, component_b, abstraction_b.port_maps)
                mapped_a = _mapped_ports(linked, instance_a, component_a, abstraction_a.port_maps)
                for logical_port, ports_a in mapped_a.items():
                    for a, b in product(ports_a, mapped_b.get(logical_port, [])):
                        if (a.label, b.label, logical_port) in seen:
                            continue
                        seen.add((a.label, b.label, logical_port))
                        yield _Connection(
                            a,
                            b,
                            f"interconnection '{interconnection.name}'",
                            f" through logical port '{logical_port}'",
                            f"{linked.vlnv}/{interconnection.name}",
                        )


def _value(
    expression: Union[ipxact.Parameter, ipxact.Expression], parameters: List[ipxact.Parameter]
) -> Union[int, float, str]:
    # Two components may write one value differently, e.g. 32 and a parameter that is 32. A value
    # that does not evaluate to a number, e.g. a type name, is compared as written.
    try:
        return evaluate(expression, parameter_resolver(parameters))
    except ExpressionError:
        return expression.value.value if isinstance(expression, ipxact.Parameter) else expression.value


def _type_parameters(
    type_parameters: List[ipxact.ModuleParameter], parameters: List[ipxact.Parameter]
) -> FrozenSet[Tuple[str, object]]:
    return frozenset((parameter.name, _value(parameter, parameters)) for parameter in type_parameters)


def _struct_type(port: _ConnectedPort) -> FrozenSet[Tuple[str, FrozenSet[str], FrozenSet[Tuple[str, object]]]]:
    """The typeName, typeDefinitions and typeParameters of each structPortTypeDef of an unpacked
    port. A port has one structPortTypeDef per set of views, and two components need not name
    their views alike, so viewRefs are left out; so is role, the SystemVerilog modport, which
    differs between the two ends of an interface.
    """
    assert port.structured is not None
    return frozenset(
        (
            type_def.type_name,
            frozenset(definition.value for definition in type_def.type_definitions),
            _type_parameters(type_def.type_parameters, port.parameters),
        )
        for type_def in port.structured.struct_port_type_defs
    )


def _describe(port: _ConnectedPort) -> str:
    if port.structured is None:
        return "wire"
    return f"{'packed' if port.structured.packed else 'unpacked'} {port.structured.struct_type}"


def _incompatibility(a: _ConnectedPort, b: _ConnectedPort) -> Optional[str]:
    """None if a and b are compatible, following cases a) to d) of SCR 6.50; otherwise the detail
    to add to the message, which may be empty.
    """
    if a.structured is None or b.structured is None:
        structured = a.structured or b.structured
        if structured is None or structured.packed:  # a) and b)
            return None
    elif a.structured.packed and b.structured.packed:  # c)
        return None
    elif not a.structured.packed and not b.structured.packed:  # d)
        if a.structured.struct_type != b.structured.struct_type:
            return ""
        if _struct_type(a) == _struct_type(b):
            return None
        return ": their typeName, typeDefinition or typeParameters differ"
    return ""


def _integer(expression: ipxact.Expression, parameters: List[ipxact.Parameter]) -> Optional[int]:
    try:
        value = evaluate(expression, parameter_resolver(parameters))
    except ExpressionError:
        return None
    return int(value) if float(value).is_integer() else None


def _sizes(
    bounds: Sequence[Union[ipxact.ArrayBound, ipxact.Vector, ipxact.Range]], parameters: List[ipxact.Parameter]
) -> Optional[List[int]]:
    sizes = []
    for bound in bounds:
        left, right = _integer(bound.left, parameters), _integer(bound.right, parameters)
        if left is None or right is None:
            return None
        sizes.append(abs(left - right) + 1)
    return sizes


def _shape(
    wire: Optional[ipxact.WirePort],
    structured: Optional[ipxact.StructuredPort],
    arrays: Sequence[ipxact.ArrayBound],
    parameters: List[ipxact.Parameter],
) -> Optional[Tuple[List[int], int]]:
    """The dimensions of a wire or packed structured (sub)port, arrays then vectors as B.1.7 a)
    orders them, and the number of bits of one element; None if they are not known.
    """
    if wire is not None:
        vectors: Sequence[ipxact.Vector] = wire.vectors
        element: Optional[int] = 1
    elif structured is not None and structured.packed:
        vectors, element = structured.vectors, _content_bits(structured, parameters)
    else:
        return None
    dimensions = _sizes(list(arrays) + list(vectors), parameters)
    if dimensions is None or element is None:
        return None
    return dimensions, element


def _content_bits(structured: ipxact.StructuredPort, parameters: List[ipxact.Parameter]) -> Optional[int]:
    """The bits of one element of a packed struct or union: the sum, or the widest, of its subPorts.
    Unknown without subPorts, e.g. a port whose type is only named by its structPortTypeDef, and
    for an interface, which cannot be packed (SCR 6.59).
    """
    if structured.struct_type == "interface" or not structured.sub_ports:
        return None
    members = []
    for sub_port in structured.sub_ports:
        shape = _shape(sub_port.wire, sub_port.structured, sub_port.arrays, parameters)
        if shape is None:
            return None
        members.append(prod(shape[0]) * shape[1])
    return max(members) if structured.struct_type == "union" else sum(members)


def _bit_count(port: _ConnectedPort) -> Optional[int]:
    """The number of bits the reference to `port` selects, or None if it is not known. Without a
    partSelect, all of the (sub)port, as SCR 6.24 says. A partSelect's indices each pick one
    element of a dimension, arrays first, and its range then selects consecutive elements of the
    next dimension, or bits when no dimension is left (C.22.2).
    """
    shape = _shape(port.wire, port.structured, port.arrays, port.parameters) if port.selection_known else None
    if shape is None:
        return None
    dimensions, element = shape
    if port.part_select is None:
        return prod(dimensions) * element
    if len(port.part_select.indices) > len(dimensions):
        return None  # SCR 6.55's to report
    remaining = dimensions[len(port.part_select.indices):]
    if port.part_select.range is None:
        return prod(remaining) * element
    selected = _sizes([port.part_select.range], port.parameters)
    if selected is None:
        return None
    if not remaining:
        return selected[0]
    return selected[0] * prod(remaining[1:]) * element


_SOCKETS = frozenset({"simple_socket", "multi_socket", "tlm_socket"})


def _kind(port: ipxact.TransactionalPort) -> Optional[str]:
    if port.kind == "custom" and port.kind_custom:
        return f"custom '{port.kind_custom}'"
    return port.kind


def _payload(protocol: ipxact.Protocol) -> Optional[Tuple[Optional[str], str, Optional[str], bool]]:
    payload = protocol.payload
    if payload is None:
        return None
    return payload.name, payload.type, payload.extension, payload.extension_mandatory


def _trans_type_defs_compatible(
    x: ipxact.TransTypeDef, x_parameters: List[ipxact.Parameter], y: ipxact.TransTypeDef, y_parameters: List[ipxact.Parameter]
) -> bool:
    """Case f) of SCR 6.22. A serviceTypeDef whose typeName is implicit "should not be checked by
    SCRs" (6.15.22.2 a), so it is left out; so is typeName, which differs between e.g. an sc_port
    and the sc_export it connects to.
    """
    if _type_parameters(x.type_parameters, x_parameters) != _type_parameters(y.type_parameters, y_parameters):
        return False
    x_services = {s.type_name for s in x.service_type_defs if not s.type_name_implicit}
    y_services = {s.type_name for s in y.service_type_defs if not s.type_name_implicit}
    return not x_services or not y_services or x_services == y_services


def _transactional_incompatibilities(a: _ConnectedPort, b: _ConnectedPort) -> List[str]:
    """What makes two transactional ports incompatible, following cases a) to f) of SCR 6.22. An
    element only one of them has is not compared, except transTypeDefs, which both or neither
    shall have. A port has one transTypeDef per set of views, so each transTypeDef of one port
    shall be compatible with one of the other's.

    Case a) is about the two sides of a connection. A port of the component containing the design
    is not one: it exports the inner port it connects to, with the same initiative, so a) is not
    checked when one of them is such a port.
    """
    x, y = a.transactional, b.transactional
    assert x is not None and y is not None
    problems = []
    if (
        not a.external
        and not b.external
        and x.initiative == y.initiative
        and x.initiative in (ipxact.Initiative.REQUIRES, ipxact.Initiative.PROVIDES)
    ):  # a)
        problems.append(f"both have initiative {x.initiative.value}")
    if x.kind and y.kind and _kind(x) != _kind(y) and not (x.kind in _SOCKETS and y.kind in _SOCKETS):  # b)
        problems.append(f"kinds {_kind(x)} and {_kind(y)}")
    if x.bus_width and y.bus_width and _value(x.bus_width, a.parameters) != _value(y.bus_width, b.parameters):  # c)
        problems.append(f"busWidths {x.bus_width.value} and {y.bus_width.value}")
    if x.protocol and y.protocol:
        if x.protocol.protocol_type != y.protocol.protocol_type:  # d) and e)
            problems.append(f"protocolTypes {x.protocol.protocol_type} and {y.protocol.protocol_type}")
        elif x.protocol.protocol_type == "custom" and None not in (_payload(x.protocol), _payload(y.protocol)):
            if _payload(x.protocol) != _payload(y.protocol):  # e)
                problems.append("their payloads differ")
    if bool(x.trans_type_defs) != bool(y.trans_type_defs):
        problems.append("only one of them has transTypeDefs")
    elif not all(
        any(_trans_type_defs_compatible(p, p_parameters, q, q_parameters) for q in others)
        for ours, p_parameters, others, q_parameters in (
            (x.trans_type_defs, a.parameters, y.trans_type_defs, b.parameters),
            (y.trans_type_defs, b.parameters, x.trans_type_defs, a.parameters),
        )
        for p in ours
    ):  # f)
        problems.append("their transTypeDefs differ in typeParameters or serviceTypeDef typeNames")
    return problems


def _structured_elements(component: ipxact.Component) -> Iterator[Tuple[str, ipxact.StructuredPort]]:
    """Every structured element of the component's ports and of their subPorts, with the path of
    the (sub)port holding it, e.g. "bus.inner".
    """

    def walk(path: str, structured: ipxact.StructuredPort) -> Iterator[Tuple[str, ipxact.StructuredPort]]:
        yield path, structured
        for sub_port in structured.sub_ports:
            if sub_port.structured is not None:
                yield from walk(f"{path}.{sub_port.name}", sub_port.structured)

    if component.model is None:
        return
    for port in component.model.ports:
        if port.structured is not None:
            yield from walk(port.name, port.structured)


def _components(linked: "LinkedDesign") -> Iterator[ipxact.Component]:
    """The components of the design's instances, then the component containing it, once each: a
    bus interface is in its component's file, not in the design."""
    components = [instance.component for instance in linked.instances.values()]
    if linked.component is not None:
        components.append(linked.component)
    seen = set()
    for component in components:
        if component.vlnv not in seen:
            seen.add(component.vlnv)
            yield component


_UNMIRRORED = {
    ipxact.InterfaceMode.MIRRORED_INITIATOR: ipxact.InterfaceMode.INITIATOR,
    ipxact.InterfaceMode.MIRRORED_TARGET: ipxact.InterfaceMode.TARGET,
    ipxact.InterfaceMode.MIRRORED_SYSTEM: ipxact.InterfaceMode.SYSTEM,
}


def _mode_constraints(
    logical_port: ipxact.AbstractionPort, bus_interface: ipxact.BusInterface, monitored: bool = False
) -> Union[ipxact.WireModeConstraints, ipxact.TransactionalModeConstraints, None]:
    """The onInitiator, onTarget or onSystem element of a logical port for the mode of the bus
    interface, looked up as if it were not mirrored; for a system interface, the onSystem element
    of its group. None when the abstraction definition gives none: then the port has no constraint
    in that mode (NOTE of 5.5.2). None for a monitor interface too, unless `monitored`: then the
    element of the mode it monitors.
    """
    definition = logical_port.wire or logical_port.transactional
    if definition is None:
        return None
    mode, group = bus_interface.mode, None
    if mode is ipxact.InterfaceMode.MONITOR:
        if not monitored or bus_interface.monitor is None:
            return None
        mode, group = bus_interface.monitor.interface_mode, bus_interface.monitor.group
    else:
        system = bus_interface.system or bus_interface.mirrored_system
        group = system.group if system is not None else None
    mode = _UNMIRRORED.get(mode, mode)
    if mode is ipxact.InterfaceMode.INITIATOR:
        return definition.on_initiator
    if mode is ipxact.InterfaceMode.TARGET:
        return definition.on_target
    if mode is ipxact.InterfaceMode.SYSTEM:
        return next((s.constraints for s in definition.on_system if s.group == group), None)
    return None



def _mode_element(bus_interface: ipxact.BusInterface) -> str:
    """The element of a logical port _mode_constraints looks up, e.g. "onSystem group 'g'"."""
    mode = _UNMIRRORED.get(bus_interface.mode, bus_interface.mode)
    if mode is ipxact.InterfaceMode.SYSTEM:
        system = bus_interface.system or bus_interface.mirrored_system
        return f"onSystem group '{system.group if system is not None else ''}'"
    element = "onInitiator" if mode is ipxact.InterfaceMode.INITIATOR else "onTarget"
    return f"{element}, as the interface is mirrored" if bus_interface.mode in _UNMIRRORED else element


def _phantom(port: ipxact.Port) -> bool:
    if port.wire is not None:
        return port.wire.direction is ipxact.Direction.PHANTOM
    if port.transactional is not None:
        return port.transactional.initiative is ipxact.Initiative.PHANTOM
    if port.structured is not None:
        return port.structured.direction is ipxact.Direction.PHANTOM or bool(port.structured.phantom)
    return False




def _path(port: str, sub_port_refs: Sequence[ipxact.SubPortReference]) -> str:
    return ".".join([port] + [r.sub_port_ref for r in sub_port_refs])


def _misplaced_part_selects(
    port: str, sub_port_refs: Sequence[ipxact.SubPortReference], part_select: Optional[ipxact.PartSelect]
) -> Iterator[str]:
    """For SCR 6.56: what is wrong with where a reference's partSelects are, one text each, to follow
    the path of the reference."""
    names = [port] + [r.sub_port_ref for r in sub_port_refs]
    rule = "a partSelect shall apply only to the (sub)port the path ends at"
    for i, reference in enumerate(sub_port_refs[:-1]):
        if reference.part_select is not None:
            yield (
                f"with a partSelect on '{'.'.join(names[: i + 2])}', which is not the end of the "
                f"path: {rule}"
            )
    if sub_port_refs and part_select is not None and sub_port_refs[-1].part_select is not None:
        yield (
            f"with a partSelect both on the reference and on its last subPortReference "
            f"'{sub_port_refs[-1].sub_port_ref}': {rule}, once"
        )

@dataclass
class _MappedElement:
    """The (sub)port a port map's physicalPort and subPorts name: exactly one of wire, structured
    and transactional is set."""

    path: str  # e.g. "bus.inner"
    wire: Optional[ipxact.WirePort]
    structured: Optional[ipxact.StructuredPort]
    transactional: Optional[ipxact.TransactionalPort]


def _port_map_element(ports: Dict[str, ipxact.Port], port_map: ipxact.PortMap) -> Optional[_MappedElement]:
    """None for a logicalTieOff, or a path that does not resolve, which are left to the other
    rules."""
    port = ports.get(port_map.physical_port) if port_map.physical_port is not None else None
    if port is None:
        return None
    wire, structured, path = port.wire, port.structured, [port.name]
    for reference in port_map.sub_port_refs:
        sub_port = next(
            (s for s in (structured.sub_ports if structured else []) if s.name == reference.sub_port_ref), None
        )
        if sub_port is None:
            return None
        wire, structured = sub_port.wire, sub_port.structured
        path.append(sub_port.name)
    transactional = port.transactional if not port_map.sub_port_refs else None
    if wire is None and structured is None and transactional is None:
        return None
    return _MappedElement(".".join(path), wire, structured, transactional)


@dataclass
class _PortMapInContext:
    """A port map of a component's bus interface, with the abstraction definition its
    abstractionType references and the logical port it names (None if it names none)."""

    component: ipxact.Component
    bus_interface: ipxact.BusInterface
    abstraction_type: ipxact.AbstractionType
    definition: ipxact.AbstractionDefinition
    port_map: ipxact.PortMap
    logical_port: Optional[ipxact.AbstractionPort]

    @property
    def location(self) -> str:
        return f"{self.component.vlnv}/{self.bus_interface.name}"

    @property
    def interface(self) -> str:
        return f"busInterface '{self.bus_interface.name}' ({self.bus_interface.mode.value})"


def _port_maps(linked: "LinkedDesign") -> Iterator[_PortMapInContext]:
    """Every port map of the components of the design (see _components) whose abstraction
    definition is in the library; one that is not there is SCR 1.2's to report."""
    for component in _components(linked):
        for bus_interface in component.bus_interfaces:
            for abstraction_type in bus_interface.abstraction_types:
                definition = linked.library.get_abstraction_definition(abstraction_type.abstraction_ref.vlnv)
                if definition is None:
                    continue
                logical_ports = {p.logical_name: p for p in definition.ports}
                for port_map in abstraction_type.port_maps:
                    yield _PortMapInContext(
                        component,
                        bus_interface,
                        abstraction_type,
                        definition,
                        port_map,
                        logical_ports.get(port_map.logical_port),
                    )


def _configure(
    parameters: Sequence[ipxact.Parameter],
    values: Dict[str, ipxact.Expression],
    outer: List[ipxact.Parameter],
) -> List[ipxact.Parameter]:
    """`parameters` with the values the configurableElementValues `values` give them, keyed by
    parameterId (B.1.4). A configured value is an expression in the scope `outer` of the
    reference, so it is evaluated there, and kept as written if it does not evaluate.
    """
    configured = []
    for parameter in parameters:
        expression = values.get(parameter.parameter_id) if parameter.parameter_id else None
        if expression is not None:
            try:
                expression = ipxact.Expression(str(evaluate(expression, parameter_resolver(outer))))
            except ExpressionError:
                pass
            parameter = replace(parameter, value=expression)
        configured.append(parameter)
    return configured


_REVERSED = {"in": "out", "out": "in", "inout": "inout", "requires": "provides", "provides": "requires", "both": "both"}

_ACCEPTED = {
    "in": ("in", "inout", "phantom"),
    "out": ("out", "inout", "phantom"),
    "inout": ("inout", "phantom"),
    "requires": ("requires", "both", "phantom"),
    "provides": ("provides", "both", "phantom"),
    "both": ("both", "phantom"),
}


def _logical_access_mismatches(
    linked: "LinkedDesign", logical_value: str, rule_id: str, rule_name: str
) -> Iterator[Diagnostic]:
    """SCR 6.2 to 6.7, for the logical ports whose abstraction definition gives logical_value as
    direction (wire ports, 6.5 to 6.7) or initiative (transactional ports, 6.2 to 6.4) in the bus
    interface's mode. Checked once per component of the design (see _port_maps).

    A direction or initiative is a constraint only when the onInitiator, onTarget or onSystem
    element gives it, though 5.7.2 and 5.10.2 give defaults (out, requires): the XSD says "If this
    element is present, the direction of this port is restricted", and the same of the initiative,
    e.g. the AXI low-power group, whose CSYSACK and CACTIVE have no direction. A structured
    (sub)port is checked with the direction of its struct or union, if it has one; an interface
    has none. allLogicalDirectionsAllowed is only an attribute of a wire. A logical port mapped to
    a port of the other style is SCR 6.12's and 6.13's to report.
    """
    wire_rule = logical_value in ("in", "out", "inout")
    attribute = "direction" if wire_rule else "initiative"
    escape = "a wire with allLogicalDirectionsAllowed" if wire_rule else "a port with allLogicalInitiativesAllowed"
    for mapped in _port_maps(linked):
        logical_port = mapped.logical_port
        if logical_port is None or (logical_port.wire if wire_rule else logical_port.transactional) is None:
            continue
        constraints = _mode_constraints(logical_port, mapped.bus_interface)
        if constraints is None or getattr(constraints, attribute) != logical_value:
            continue
        element = _port_map_element(_ports_by_name(mapped.component), mapped.port_map)
        if element is None:
            continue
        value: Union[ipxact.Direction, ipxact.Initiative, None]
        if wire_rule:
            value = element.wire.direction if element.wire else element.structured.direction if element.structured else None
            free = element.wire is not None and element.wire.all_logical_directions_allowed
        else:
            value = element.transactional.initiative if element.transactional else None
            free = element.transactional is not None and element.transactional.all_logical_initiatives_allowed
        mirrored = mapped.bus_interface.mode in _UNMIRRORED
        expected = _REVERSED[logical_value] if mirrored else logical_value
        accepted = _ACCEPTED[expected]
        if value is None or free or value.value in accepted:
            continue
        reversal = f", reversed to {expected} as the interface is mirrored" if mirrored else ""
        yield Diagnostic(
            message=(
                f"{mapped.interface} maps logical port '{logical_port.logical_name}' to port '{element.path}', "
                f"whose {attribute} is {value.value}: abstraction definition {mapped.definition.vlnv} gives "
                f"'{logical_port.logical_name}' {attribute} {logical_value}{reversal}, so the port shall be "
                f"{', '.join(accepted[:-1])} or {accepted[-1]}, or {escape}"
            ),
            severity=Severity.ERROR,
            location=mapped.location,
            rule_id=rule_id,
            rule_name=rule_name,
        )


def _find(parents: Dict[object, object], node: object) -> object:
    parents.setdefault(node, node)
    while parents[node] != node:
        parents[node] = parents[parents[node]]
        node = parents[node]
    return node


def _union(parents: Dict[object, object], a: object, b: object) -> None:
    parents[_find(parents, a)] = _find(parents, b)


def _whole(port: _ConnectedPort) -> bool:
    return port.part_select is None and port.selection_known and port.transactional is None


def _equivalence_classes(linked: "LinkedDesign") -> List[List[_ConnectedPort]]:
    """The port connection equivalence classes of the design (B.1.6), with the (sub)ports in each.
    Logical ports are nodes too, one per logical port of each bus interface, so a), port maps,
    links the (sub)ports a bus interface maps to one logical port; b), an interconnection, links
    that node to the same logical port of the other interfaces using the same abstraction
    definition, and so does a monitorInterconnection (7.3.2.2 refers to SCR 6.9); c), an
    adHocConnection without tiedValue (see _connections), links its ports.

    Only references to all of a (sub)port are followed: one with a partSelect, or a port map with
    a logical range, may connect some bits only, e.g. two outputs each driving half of a bus,
    which are not in one class bit by bit. Leaving those out may miss a class, never makes one.
    """
    parents: Dict[object, object] = {}
    members: Dict[str, _ConnectedPort] = {}

    def add(port: _ConnectedPort, node: object) -> None:
        members.setdefault(port.label, port)
        _union(parents, port.label, node)

    def map_ports(instance_name: Optional[str], component: ipxact.Component) -> None:
        ports = _ports_by_name(component)
        parameters = _configured_parameters(linked, instance_name)
        for bus_interface in component.bus_interfaces:
            for abstraction_type in bus_interface.abstraction_types:
                for port_map in abstraction_type.port_maps:
                    port = ports.get(port_map.physical_port) if port_map.physical_port is not None else None
                    if port is None or port_map.is_informative or port_map.logical_range is not None:
                        continue
                    connected = _connected_port(
                        parameters, port, port_map.sub_port_refs, port_map.part_select, instance_name
                    )
                    if connected is not None and _whole(connected):
                        logical = (instance_name, bus_interface.name, abstraction_type.abstraction_ref.vlnv)
                        add(connected, logical + (port_map.logical_port,))

    for instance in linked.instances.values():
        map_ports(instance.instance_name, instance.component)
    if linked.component is not None:
        map_ports(None, linked.component)

    connected_interfaces = [
        [(instance_name, bus_interface) for instance_name, bus_interface, _ in _interconnection_ends(linked, i)]
        for i in linked.interconnections
    ] + [
        [(e.instance.instance_name, e.bus_interface) for e in [m.monitored_active_interface] + m.monitor_interfaces]
        for m in linked.monitor_interconnections
    ]
    for interfaces in connected_interfaces:
        ends = [
            (instance_name, bus_interface.name, abstraction_type)
            for instance_name, bus_interface in interfaces
            for abstraction_type in bus_interface.abstraction_types
        ]
        for (instance_a, interface_a, abstraction_a), (instance_b, interface_b, abstraction_b) in combinations(ends, 2):
            vlnv = abstraction_a.abstraction_ref.vlnv
            if vlnv != abstraction_b.abstraction_ref.vlnv:
                continue
            for logical_port in {m.logical_port for m in abstraction_a.port_maps + abstraction_b.port_maps}:
                _union(parents, (instance_a, interface_a, vlnv, logical_port), (instance_b, interface_b, vlnv, logical_port))

    for ad_hoc, ports in _ad_hoc_ports(linked):
        whole = [port for port in ports if _whole(port)]
        if ad_hoc.tied_value is None and len(whole) > 1:
            for port in whole:
                add(port, whole[0].label)

    classes: Dict[object, List[_ConnectedPort]] = {}
    for label, port in members.items():
        classes.setdefault(_find(parents, label), []).append(port)
    return list(classes.values())


def _drives(port: _ConnectedPort) -> Optional[str]:
    """How a (sub)port drives its class, for SCR 6.9: an out port, unless analog, i.e. one of its
    signalTypeDefs is not digital (C.7.2.2). A port of the component containing the design is seen
    from inside: its value comes from outside when its direction is in.
    """
    direction = port.wire.direction if port.wire else port.structured.direction if port.structured else None
    if port.external:
        return "in, driven from outside the design" if direction is ipxact.Direction.IN else None
    if direction is not ipxact.Direction.OUT:
        return None
    if port.wire is not None and any(t.signal_type != "digital" for t in port.wire.signal_type_defs):
        return None
    return "out"


@rule(
    id="SCR 6.1",
    table="B.6",
    name="LogicalPortNameExists",
    single_doc_check=False,
    post_config=False,
    description=(
        "The value of the name subelement of any logicalPort element within an "
        "abstractionType element shall match the value of a logicalName element of the "
        "abstraction definition referenced by the abstractionType element."
    ),
)
def _check_logical_port_names_exist(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per component of the design (see _port_maps), once per logical port name of
    each abstractionType. An abstraction definition that extends another restates all its ports
    (5.12.2), so only the referenced one is looked up.
    """
    reported = set()
    for mapped in _port_maps(linked):
        key = (mapped.location, id(mapped.abstraction_type), mapped.port_map.logical_port)
        if mapped.logical_port is not None or key in reported:
            continue
        reported.add(key)
        yield Diagnostic(
            message=(
                f"{mapped.interface} maps logical port '{mapped.port_map.logical_port}', which abstraction "
                f"definition {mapped.definition.vlnv} does not define"
            ),
            severity=Severity.ERROR,
            location=mapped.location,
            rule_id="SCR 6.1",
            rule_name="LogicalPortNameExists",
        )


@rule(
    id="SCR 6.2",
    table="B.6",
    name="LogPortRequiresPortDir",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by an abstractionType specifies an "
        "initiative value for a logical transactional port of requires for that interface mode "
        "of bus interface, the port map shall map that logical port only to a component port "
        "with an initiative value of requires, both, or phantom or to a component port with an "
        "allLogicalInitiativesAllowed attribute with the value true. For system interfaces, "
        "the port initiative values shall be looked up from the onSystem element with the "
        "group name matching that of the abstractionType’s abstraction-definition. For "
        "mirrored interfaces, the bus port initiative values shall be reversed before doing "
        "the comparison."
    ),
)
def _check_logical_requires_port_initiatives(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """See _logical_access_mismatches()."""
    return _logical_access_mismatches(linked, "requires", "SCR 6.2", "LogPortRequiresPortDir")


@rule(
    id="SCR 6.3",
    table="B.6",
    name="LogPortProvidesPortDir",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by an abstractionType specifies an "
        "initiative value for a logical transactional port of provides for that interface mode "
        "of bus or abstractor interface, the port map shall map that logical port only to a "
        "component port with an initiative value of provides, both, or phantom or to a "
        "component port with an allLogicalInitiativesAllowed attribute with the value true. "
        "For system interfaces, the port initiative values shall be looked up from the "
        "onSystem element with the group name matching that of the abstractionType’s "
        "abstraction-definition. For mirrored interfaces, the bus port initiative values shall "
        "be reversed before doing the comparison."
    ),
)
def _check_logical_provides_port_initiatives(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """See _logical_access_mismatches()."""
    return _logical_access_mismatches(linked, "provides", "SCR 6.3", "LogPortProvidesPortDir")


@rule(
    id="SCR 6.4",
    table="B.6",
    name="LogPortBothPortDir",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by an abstractionType specifies an "
        "initiative value for a logical transactional port of both for that interface mode of "
        "the bus or abstraction interface and if the bus interface has a port map, the port "
        "map shall map that logical port only to a component port with an initiative value of "
        "both or phantom or to a component port with an allLogicalInitiativesAllowed attribute "
        "with the value true. For system interfaces, the port initiative values shall be "
        "looked up from the onSystem element with the group name matching that of the "
        "abstractionType’s abstraction-definition. For mirrored interfaces, the bus port "
        "initiative values shall be reversed before doing the comparison."
    ),
)
def _check_logical_both_port_initiatives(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """See _logical_access_mismatches(). The rule's "if the bus interface has a port map" changes
    nothing here: without one, there is no port map to check."""
    return _logical_access_mismatches(linked, "both", "SCR 6.4", "LogPortBothPortDir")


@rule(
    id="SCR 6.5",
    table="B.6",
    name="LogPortInPortDir",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by an abstractionType specifies a direction "
        "for a logical wire port of in for that interface mode of bus interface, the port map "
        "shall map that logical port only to a component port with a direction of in, inout, "
        "or phantom or to a component port with an allLogicalDirectionsAllowed attribute with "
        "the value true. For system interfaces, the port directions shall be looked up from "
        "the onSystem element with the group name matching that of the abstractionType’s "
        "abstraction-definition. For mirrored interfaces, the bus port directions shall be "
        "reversed before doing the comparison."
    ),
)
def _check_logical_in_port_directions(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """See _logical_access_mismatches()."""
    return _logical_access_mismatches(linked, "in", "SCR 6.5", "LogPortInPortDir")


@rule(
    id="SCR 6.6",
    table="B.6",
    name="LogPortOutPortDir",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by an abstractionType specifies a direction "
        "for a logical wire port of out for that interface mode of bus interface, the port map "
        "shall map that logical port only to a component port with a direction of out, inout, "
        "or phantom or to a component port with an allLogicalDirectionsAllowed attribute with "
        "the value true. For system interfaces, the port directions shall be looked up from "
        "the onSystem element with the group name matching that of the abstractionType’s "
        "abstraction-definition. For mirrored interfaces, the bus port directions shall be "
        "reversed before doing the comparison."
    ),
)
def _check_logical_out_port_directions(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """See _logical_access_mismatches()."""
    return _logical_access_mismatches(linked, "out", "SCR 6.6", "LogPortOutPortDir")


@rule(
    id="SCR 6.7",
    table="B.6",
    name="LogPortInoutPortDir",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by an abstractionType specifies a direction "
        "for a logical wire port of inout for that interface mode of bus interface, the port "
        "map shall map that logical port only to a component port with a direction of inout or "
        "phantom or to a component port with an allLogicalDirectionsAllowed attribute with the "
        "value true. For system interfaces, the port directions shall be looked up from the "
        "onSystem element with the group name matching that of the abstractionType’s "
        "abstraction-definition. For mirrored interfaces, the bus port directions shall be "
        "reversed before doing the comparison."
    ),
)
def _check_logical_inout_port_directions(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """See _logical_access_mismatches()."""
    return _logical_access_mismatches(linked, "inout", "SCR 6.7", "LogPortInoutPortDir")


@rule(
    id="SCR 6.8",
    table="B.6",
    name="LogPortPresence",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by an abstractionType specifies, for a port, "
        "a presence value of required for that interface mode of bus interface and if the bus "
        "interface has a port map, the port shall be in that port map. For system interfaces, "
        "the port presence shall be looked up from the onSystem element with the group name "
        "matching that of the abstractionType’s abstraction-definition. Mirrored bus "
        "interfaces shall be looked up as if they were not mirrored. Port maps are optional, "
        "even on buses with required ports. The third possible presence value (optional) "
        "neither forces nor forbids the inclusion of the port in the port map. Presence does "
        "not apply to interfaces of type monitor."
    ),
)
def _check_required_logical_ports_mapped(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per component of the design (see _components), for each abstractionType with
    at least one portMap, against its abstraction definition in the library; one that is not there
    is SCR 1.2's to report. A port map with isInformative or a logicalTieOff still has the port in
    it. Applies to wire and transactional logical ports.
    """
    for component in _components(linked):
        for bus_interface in component.bus_interfaces:
            if bus_interface.mode is ipxact.InterfaceMode.MONITOR:
                continue
            for abstraction_type in bus_interface.abstraction_types:
                if not abstraction_type.port_maps:
                    continue
                definition = linked.library.get_abstraction_definition(abstraction_type.abstraction_ref.vlnv)
                if definition is None:
                    continue
                mapped = {port_map.logical_port for port_map in abstraction_type.port_maps}
                missing = []
                for logical_port in definition.ports:
                    constraints = _mode_constraints(logical_port, bus_interface)
                    if (
                        constraints is not None
                        and constraints.presence is ipxact.Presence.REQUIRED
                        and logical_port.logical_name not in mapped
                    ):
                        missing.append(f"'{logical_port.logical_name}'")
                if missing:
                    yield Diagnostic(
                        message=(
                            f"busInterface '{bus_interface.name}' ({bus_interface.mode.value}) has a port map "
                            f"for abstraction definition {definition.vlnv}, but does not map its required "
                            f"logical port{'s' if len(missing) > 1 else ''} {', '.join(missing)}"
                        ),
                        severity=Severity.ERROR,
                        location=f"{component.vlnv}/{bus_interface.name}",
                        rule_id="SCR 6.8",
                        rule_name="LogPortPresence",
                    )


@rule(
    id="SCR 6.9",
    table="B.6",
    name="OneWireDriver",
    single_doc_check=False,
    post_config=True,
    description="Only one component port in a port connection equivalence class may have the direction out, unless it is an analog port.",
)
def _check_one_wire_driver(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """See _equivalence_classes() for how the classes are built, and _drives() for what counts as
    a driver. One diagnostic per class.
    """
    for members in _equivalence_classes(linked):
        drivers = [(port, how) for port in members for how in [_drives(port)] if how is not None]
        if len(drivers) < 2:
            continue
        yield Diagnostic(
            message=(
                f"{len(drivers)} ports drive one port connection equivalence class: "
                + ", ".join(f"{port.label} ({how})" for port, how in drivers)
                + "; the class holds "
                + ", ".join(port.label for port in members)
            ),
            severity=Severity.ERROR,
            location=str(linked.vlnv),
            rule_id="SCR 6.9",
            rule_name="OneWireDriver",
        )


stub(
    id="SCR 6.10",
    table="B.6",
    name="OneTransactionalDriver",
    single_doc_check=False,
    post_config=True,
    description="Only one component port in a port connection equivalence class may have the initiative requires.",
)

stub(
    id="SCR 6.11",
    table="B.6",
    name="ExtendedLogPortsExist",
    single_doc_check=False,
    post_config=True,
    description=(
        "If abstraction definition A extends abstraction definition B, then abstraction "
        "definition A shall have port elements for every port declared in abstraction "
        "definition B. If a port in abstraction definition B is not used in bus interfaces "
        "using abstraction definition A, then, in abstraction definition A, that port shall "
        "have a presence value of illegal for all bus interface modes."
    ),
)

@rule(
    id="SCR 6.12",
    table="B.6",
    name="LogicalWireToPhysicalWireOrStructured",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by a bus or abstraction interface specifies "
        "a port is a wire port (i.e., the port element contains a wire subelement), the port "
        "map shall map that logical port only to a wire component port or a structured "
        "component (sub)port. If the physical port references a structured (sub)port then the "
        "(sub)port attribute packed value shall be true or the logical port shall not have a "
        "width."
    ),
)
def _check_logical_wire_port_mapped_to_wire_or_structured(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per component of the design (see _port_maps); abstractor interfaces are not.
    The width is that of the onInitiator, onTarget or onSystem element of the interface's mode, or
    of the mode a monitor interface monitors: the logical port has none if that element has none.
    An interface is never packed (SCR 6.59).
    """
    for mapped in _port_maps(linked):
        logical_port = mapped.logical_port
        if logical_port is None or logical_port.wire is None:
            continue
        element = _port_map_element(_ports_by_name(mapped.component), mapped.port_map)
        if element is None:
            continue
        name = logical_port.logical_name
        if element.transactional is not None:
            problem = f"to port '{element.path}', which is transactional"
        elif element.structured is not None and not element.structured.packed:
            constraints = _mode_constraints(logical_port, mapped.bus_interface, monitored=True)
            if not isinstance(constraints, ipxact.WireModeConstraints) or constraints.width is None:
                continue
            struct_type = element.structured.struct_type
            kind = "an interface" if struct_type == "interface" else f"an unpacked {struct_type}"
            problem = (
                f"to port '{element.path}', {kind}, though abstraction definition "
                f"{mapped.definition.vlnv} gives '{name}' a width"
            )
        else:
            continue
        yield Diagnostic(
            message=f"{mapped.interface} maps wire logical port '{name}' {problem}",
            severity=Severity.ERROR,
            location=mapped.location,
            rule_id="SCR 6.12",
            rule_name="LogicalWireToPhysicalWireOrStructured",
        )


@rule(
    id="SCR 6.13",
    table="B.6",
    name="LogicalTransToPhysicalTrans",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition referenced by a bus or abstraction interface specifies "
        "a port is a transactional port (i.e., the port element contains a transactional "
        "subelement), the port map shall map that logical port only to a transactional "
        "component port."
    ),
)
def _check_logical_transactional_port_mapped_to_transactional(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per component of the design (see _port_maps); abstractor interfaces are not.
    A logicalTieOff, or a physical port or subPort that does not resolve, is left to the other
    rules (see _port_map_element). A subPort is never transactional."""
    for mapped in _port_maps(linked):
        logical_port = mapped.logical_port
        if logical_port is None or logical_port.transactional is None:
            continue
        element = _port_map_element(_ports_by_name(mapped.component), mapped.port_map)
        if element is None or element.transactional is not None:
            continue
        kind = "a wire port" if element.wire is not None else "a structured port"
        yield Diagnostic(
            message=(
                f"{mapped.interface} maps transactional logical port '{logical_port.logical_name}' "
                f"to port '{element.path}', which is {kind}, not a transactional port"
            ),
            severity=Severity.ERROR,
            location=mapped.location,
            rule_id="SCR 6.13",
            rule_name="LogicalTransToPhysicalTrans",
        )


@rule(
    id="SCR 6.14",
    table="B.6",
    name="LogPortSystemRefExists",
    single_doc_check=False,
    post_config=False,
    description=(
        "The value of the group subelement of an onSystem element shall match the value of "
        "one of the system group names referenced in the bus definition referenced by the "
        "abstraction definition containing the onSystem element."
    ),
)
def _check_on_system_groups_defined(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per abstraction definition that a bus interface of a component of the design
    references (see _components), against the bus definition its busType references; a document
    that is not in the library is SCR 1.2's to report. One diagnostic per logical port and group.
    """
    seen = set()
    for component in _components(linked):
        for bus_interface in component.bus_interfaces:
            for abstraction_type in bus_interface.abstraction_types:
                definition = linked.library.get_abstraction_definition(abstraction_type.abstraction_ref.vlnv)
                if definition is None or definition.vlnv in seen:
                    continue
                seen.add(definition.vlnv)
                bus_definition = linked.library.get_bus_definition(definition.bus_type.vlnv)
                if bus_definition is None:
                    continue
                names = [name.value for name in bus_definition.system_group_names]
                for logical_port in definition.ports:
                    port = logical_port.wire or logical_port.transactional
                    groups = dict.fromkeys(s.group for s in port.on_system) if port is not None else {}
                    for group in groups:
                        if group in names:
                            continue
                        named = ", ".join(f"'{n}'" for n in names) if names else "none"
                        yield Diagnostic(
                            message=(
                                f"abstraction definition {definition.vlnv} gives logical port "
                                f"'{logical_port.logical_name}' an onSystem element of group '{group}', which is "
                                f"not a systemGroupName of bus definition {bus_definition.vlnv} (it names {named})"
                            ),
                            severity=Severity.ERROR,
                            location=f"{definition.vlnv}/{logical_port.logical_name}",
                            rule_id="SCR 6.14",
                            rule_name="LogPortSystemRefExists",
                        )


@rule(
    id="SCR 6.15",
    table="B.6",
    name="SystemGroupDefined",
    single_doc_check=False,
    post_config=False,
    description=(
        "The value of the group subelement of a system element shall match the value of one "
        "of the system group names referenced in the bus definition referenced by the bus "
        "interface containing the onSystem element."
    ),
)
def _check_system_groups_defined(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per component of the design (see _components), against the bus definition the
    bus interface's busType references; one that is not in the library is SCR 1.2's to report. The
    rule names the system element only: the group of a mirroredSystem or monitor interface connected
    to a system interface has to match that interface's (SCR 2.13 and 4.4).
    """
    for component in _components(linked):
        for bus_interface in component.bus_interfaces:
            if bus_interface.system is None:
                continue
            bus_definition = linked.library.get_bus_definition(bus_interface.bus_type.vlnv)
            if bus_definition is None:
                continue
            names = [name.value for name in bus_definition.system_group_names]
            group = bus_interface.system.group
            if group in names:
                continue
            named = ", ".join(f"'{n}'" for n in names) if names else "none"
            yield Diagnostic(
                message=(
                    f"busInterface '{bus_interface.name}' (system) names group '{group}', which is not a "
                    f"systemGroupName of bus definition {bus_definition.vlnv} (it names {named})"
                ),
                severity=Severity.ERROR,
                location=f"{component.vlnv}/{bus_interface.name}",
                rule_id="SCR 6.15",
                rule_name="SystemGroupDefined",
            )


@rule(
    id="SCR 6.16",
    table="B.6",
    name="CantMapIllegalPresencePort",
    single_doc_check=False,
    post_config=True,
    description=(
        "If the abstraction definition defines ports with a presence value of illegal for a "
        "given interface mode, then the indicated ports may not appear in the port map of a "
        "bus interface of that mode type. For system interfaces, the port presence shall be "
        "looked up from the onSystem element with the group name matching that of the bus or "
        "abstraction interfaces. Mirrored bus and abstraction interfaces shall be looked up as "
        "if they were not mirrored. Port maps are optional, even on buses with required ports. "
        "The third possible presence value (optional) neither forces nor forbids the inclusion "
        "of the port in the port map."
    ),
)
def _check_illegal_logical_ports_not_mapped(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per component of the design (see _port_maps), once per logical port of each
    abstractionType. The presence is looked up as for SCR 6.8 (see _mode_constraints). A monitor
    interface is of mode monitor, for which an abstraction definition gives no presence, so it is
    not checked. Any port map that names the logical port counts, an informative one or a
    logicalTieOff too: the port appears in the port map.
    """
    reported = set()
    for mapped in _port_maps(linked):
        logical_port = mapped.logical_port
        if logical_port is None:
            continue
        constraints = _mode_constraints(logical_port, mapped.bus_interface)
        if constraints is None or constraints.presence is not ipxact.Presence.ILLEGAL:
            continue
        key = (mapped.location, id(mapped.abstraction_type), logical_port.logical_name)
        if key in reported:
            continue
        reported.add(key)
        yield Diagnostic(
            message=(
                f"{mapped.interface} maps logical port '{logical_port.logical_name}', which abstraction definition "
                f"{mapped.definition.vlnv} makes illegal in {_mode_element(mapped.bus_interface)}"
            ),
            severity=Severity.ERROR,
            location=mapped.location,
            rule_id="SCR 6.16",
            rule_name="CantMapIllegalPresencePort",
        )


stub(
    id="SCR 6.17",
    table="B.6",
    name="PhysicalPortRangeExists",
    single_doc_check=True,
    post_config=False,
    description="The range of a physicalPort shall be a subset of the range of the referenced port in the component’s model element.",
)


@rule(
    id="SCR 6.18",
    table="B.6",
    name="LogicalRangeMatchesPhysical",
    single_doc_check=True,
    post_config=False,
    description="Within any portMap, the sizes of the ranges of the physicalPort and the logicalPort shall be equal.",
)
def _check_logical_range_matches_physical(document: object) -> Iterator[Diagnostic]:
    """A single-document check, so the sizes are worked out with the parameters' default values:
    the logical range with those of the component and of the bus interface, as for SCR 6.19, and
    the physical side with those of the component and of the port. The physical side is the
    (sub)port the port map names, or what its partSelect selects, counted as for SCR 6.24
    (_bit_count). A port map without a logicalRange takes the size of its physical side (B.1.7 b).
    Left out when either size is not known: a logicalTieOff, a physical port or subPort that does
    not resolve, a transactional port, or an expression that does not evaluate.
    """
    if not isinstance(document, ipxact.Component):
        return
    ports = _ports_by_name(document)
    for bus_interface in document.bus_interfaces:
        logical_parameters = list(document.parameters) + list(bus_interface.parameters)
        for abstraction_type in bus_interface.abstraction_types:
            for port_map in abstraction_type.port_maps:
                logical_range = port_map.logical_range
                port = ports.get(port_map.physical_port) if port_map.physical_port is not None else None
                if logical_range is None or port is None:
                    continue
                physical = _connected_port(
                    list(document.parameters), port, port_map.sub_port_refs, port_map.part_select, None
                )
                physical_bits = _bit_count(physical) if physical is not None else None
                left = _integer(logical_range.left, logical_parameters)
                right = _integer(logical_range.right, logical_parameters)
                if physical_bits is None or left is None or right is None:
                    continue
                logical_bits = abs(left - right) + 1
                if logical_bits == physical_bits:
                    continue
                path = ".".join([port.name] + [r.sub_port_ref for r in port_map.sub_port_refs])
                selected = " part of" if port_map.part_select is not None else ""
                yield Diagnostic(
                    message=(
                        f"busInterface '{bus_interface.name}' ({bus_interface.mode.value}) maps logical "
                        f"range [{left}:{right}] of logical port '{port_map.logical_port}' "
                        f"({logical_bits} bits) to{selected} port '{path}' ({physical_bits} bits): the "
                        f"sizes shall be equal"
                    ),
                    severity=Severity.ERROR,
                    location=f"{document.vlnv}/{bus_interface.name}",
                    rule_id="SCR 6.18",
                    rule_name="LogicalRangeMatchesPhysical",
                )


@rule(
    id="SCR 6.19",
    table="B.6",
    name="LogicalRangeWithinDefinition",
    single_doc_check=False,
    post_config=False,
    description=(
        "If the abstraction definition port referenced by a logicalPort has a width defined, "
        "all elements in the range of the logical port shall be between width-1 and 0."
    ),
)
def _check_logical_range_within_width(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked once per component of the design (see _port_maps). The width is that of the
    interface's mode, as for SCR 6.12, evaluated with the abstraction definition's parameters as the
    abstractionRef's configurableElementValues set them; the range, with the parameters of the
    component and of the bus interface. Left out when either does not evaluate.
    """
    for mapped in _port_maps(linked):
        logical_port, logical_range = mapped.logical_port, mapped.port_map.logical_range
        if logical_port is None or logical_port.wire is None or logical_range is None:
            continue
        constraints = _mode_constraints(logical_port, mapped.bus_interface, monitored=True)
        if not isinstance(constraints, ipxact.WireModeConstraints) or constraints.width is None:
            continue
        component_parameters = list(mapped.component.parameters) + list(mapped.bus_interface.parameters)
        definition_parameters = _configure(
            mapped.definition.parameters,
            mapped.abstraction_type.abstraction_ref.config_element_values,
            component_parameters,
        )
        width = _integer(constraints.width, definition_parameters)
        left = _integer(logical_range.left, component_parameters)
        right = _integer(logical_range.right, component_parameters)
        if width is None or left is None or right is None:
            continue
        if 0 <= left < width and 0 <= right < width:
            continue
        yield Diagnostic(
            message=(
                f"{mapped.interface} maps range [{left}:{right}] of logical port '{logical_port.logical_name}', "
                f"which abstraction definition {mapped.definition.vlnv} gives a width of {width}: the range "
                f"shall be within [{width - 1}:0]"
            ),
            severity=Severity.ERROR,
            location=mapped.location,
            rule_id="SCR 6.19",
            rule_name="LogicalRangeWithinDefinition",
        )


def _overlapping_logical_bits(
    component: ipxact.Component, parameters: List[ipxact.Parameter]
) -> Iterator[Tuple[ipxact.BusInterface, str, Tuple[int, int], Tuple[int, int]]]:
    """For SCR 6.20: each port map of `component` that maps logical bits an earlier port map of the
    same abstractionType already maps, as (bus interface, logical port, the earlier bits, its bits).
    The bits are worked out with `parameters`, the component's, and the bus interface's: a port
    map's logicalRange, or [n-1:0] for the n bits of its physical side (B.1.7 b). A port map whose
    bits are not known is left out. Each abstractionType is checked on its own, as each maps the
    ports for its own views. An informative port map counts: the rule speaks of every logicalPort
    element.
    """
    ports = _ports_by_name(component)
    for bus_interface in component.bus_interfaces:
        logical_parameters = parameters + list(bus_interface.parameters)
        for abstraction_type in bus_interface.abstraction_types:
            mapped: Dict[str, List[Tuple[int, int]]] = {}
            for port_map in abstraction_type.port_maps:
                bits: Optional[Tuple[int, int]] = None
                if port_map.logical_range is not None:
                    left = _integer(port_map.logical_range.left, logical_parameters)
                    right = _integer(port_map.logical_range.right, logical_parameters)
                    if left is not None and right is not None:
                        bits = (left, right)
                else:
                    port = ports.get(port_map.physical_port) if port_map.physical_port is not None else None
                    physical = (
                        _connected_port(parameters, port, port_map.sub_port_refs, port_map.part_select, None)
                        if port is not None
                        else None
                    )
                    count = _bit_count(physical) if physical is not None else None
                    if count is not None:
                        bits = (count - 1, 0)
                if bits is None:
                    continue
                low, high = min(bits), max(bits)
                for earlier in mapped.get(port_map.logical_port, []):
                    if min(earlier) <= high and low <= max(earlier):
                        yield bus_interface, port_map.logical_port, earlier, bits
                        break
                mapped.setdefault(port_map.logical_port, []).append(bits)


def _logical_bits_message(
    bus_interface: ipxact.BusInterface, logical_port: str, earlier: Tuple[int, int], bits: Tuple[int, int]
) -> str:
    return (
        f"busInterface '{bus_interface.name}' ({bus_interface.mode.value}) maps bits "
        f"[{bits[0]}:{bits[1]}] of logical port '{logical_port}', which overlap bits "
        f"[{earlier[0]}:{earlier[1]}] it already maps: a logical bit shall be mapped only once"
    )


@rule(
    id="SCR 6.20",
    table="B.6",
    name="LogicalBitsMappedOnlyOnce",
    single_doc_check=True,
    post_config=True,
    description=(
        "Within a single bus interface, no logical bit may be mapped more than once, i.e., if "
        "two or more logicalPort elements for that bus interface reference the same "
        "abstraction definition port, their ranges shall not overlap."
    ),
)
def _check_logical_bits_mapped_once(subject: object) -> Iterator[Diagnostic]:
    """Given a component, checked with its parameters' default values. Given a linked design,
    checked again for each instance with the values its configurableElementValues give (B.2), so
    a port map that overlaps only in the instance's configuration is caught. The component
    containing the design keeps its own values, so it is left to the check of its own document.
    See _overlapping_logical_bits.
    """
    from ..link.model import LinkedDesign  # not at the top: xactflow.link imports xactflow.SCR

    if isinstance(subject, ipxact.Component):
        for bus_interface, logical_port, earlier, bits in _overlapping_logical_bits(
            subject, list(subject.parameters)
        ):
            yield Diagnostic(
                message=_logical_bits_message(bus_interface, logical_port, earlier, bits),
                severity=Severity.ERROR,
                location=f"{subject.vlnv}/{bus_interface.name}",
                rule_id="SCR 6.20",
                rule_name="LogicalBitsMappedOnlyOnce",
            )
    elif isinstance(subject, LinkedDesign):
        for name, instance in subject.instances.items():
            parameters = _configured_parameters(subject, name)
            for bus_interface, logical_port, earlier, bits in _overlapping_logical_bits(
                instance.component, parameters
            ):
                yield Diagnostic(
                    message=(
                        f"component instance '{name}': "
                        f"{_logical_bits_message(bus_interface, logical_port, earlier, bits)}"
                    ),
                    severity=Severity.ERROR,
                    location=f"{subject.vlnv}/{name}",
                    rule_id="SCR 6.20",
                    rule_name="LogicalBitsMappedOnlyOnce",
                )


stub(
    id="SCR 6.21",
    table="B.6",
    name="TransactionalPortBusConnection",
    single_doc_check=False,
    post_config=False,
    description=(
        "If a transactional port in a component is mapped in a bus interface to a "
        "transactional port in an abstraction definition, then the initiative, kind, busWidth, "
        "and protocolType elements in that component port shall match those defined in the "
        "abstraction definition’s port."
    ),
)

@rule(
    id="SCR 6.22",
    table="B.6",
    name="TransactionalPortConnection",
    single_doc_check=False,
    post_config=False,
    description=(
        "Transactional ports shall be connected together (by an ad hoc connection or through "
        "an interconnection) only if they have compatible initiative, busWidth, kind, and "
        "protocol elements and if none of them contains a transTypeDefs element or all of them "
        "contain compatible transTypeDefs elements. The following definitions apply here: a) "
        "Two initiatives with any provides-requires combination are compatible. b) Two kinds "
        "are compatible if either they are equal or both are sockets (simple_socket, "
        "multi_socket, or tlm_socket). c) Two busWidths are compatible if they are equal on "
        "both side of the connection. d) Two protocols are compatible if their protocolTypes "
        "are both tlm. e) Two protocols are compatible if their protocolTypes are both custom "
        "and (if defined) their payloads are the same. f) Two transTypeDefs are compatible if "
        "their typeParameters values are equal and their serviceTypeDefs typeNames (if defined "
        "and not implicit) are the same."
    ),
)
def _check_transactional_port_connections(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checks the connections _connections() finds between two transactional ports. Initiatives
    are incompatible when both are requires or both are provides; both and phantom are compatible
    with any initiative. See _transactional_incompatibilities() for the details.
    """
    for connection in _connections(linked):
        a, b = connection.a, connection.b
        if a.transactional is None or b.transactional is None:
            continue
        problems = _transactional_incompatibilities(a, b)
        if not problems:
            continue
        yield Diagnostic(
            message=(
                f"{connection.how} connects {a.label} and {b.label}{connection.through}, which are not "
                f"compatible: {'; '.join(problems)}"
            ),
            severity=Severity.ERROR,
            location=connection.location,
            rule_id="SCR 6.22",
            rule_name="TransactionalPortConnection",
        )


@rule(
    id="SCR 6.23",
    table="B.6",
    name="CantDriveOutputPort",
    single_doc_check=True,
    post_config=True,
    description="A wire port with a direction of out shall not have a driver element.",
)
def _check_output_port_has_no_driver(subject: object) -> Iterator[Diagnostic]:
    """Checked on each component document. A port's direction and drivers are not configurable,
    so the linked design adds nothing. The rule speaks of wire ports, so the wire subPorts of a
    structured port are not checked.
    """
    if not isinstance(subject, ipxact.Component) or subject.model is None:
        return
    for port in subject.model.ports:
        if port.wire is None or port.wire.direction is not ipxact.Direction.OUT or not port.wire.drivers:
            continue
        yield Diagnostic(
            message=f"port '{port.name}' has direction out, but has a driver element",
            severity=Severity.ERROR,
            location=f"{subject.vlnv}/{port.name}",
            rule_id="SCR 6.23",
            rule_name="CantDriveOutputPort",
        )


@rule(
    id="SCR 6.24",
    table="B.6",
    name="AdHocPortWidthsMatch",
    single_doc_check=False,
    post_config=False,
    description=(
        "All wire (sub)ports and all structured (sub)ports with attribute packed set to true "
        "referenced in an ad hoc connection shall reference the same number of bits. If no "
        "range is specified for a non-scalar port, then the full range from the port "
        "definition is presumed."
    ),
)
def _check_ad_hoc_port_widths_match(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Widths are computed with each instance's configured parameter values. A reference whose
    width is not known is left out: an expression that does not evaluate, a packed structured port
    without subPorts, or a partSelect on a subPort that is not the last of the path (SCR 6.56).
    The ports of an adHocConnection with a tiedValue are each tied to it on their own (7.5.2 b),
    not connected together, so they are not compared.
    """
    for ad_hoc, ports in _ad_hoc_ports(linked):
        if ad_hoc.tied_value is not None:
            continue
        widths = []
        for port in ports:
            if port.transactional is not None or (port.structured is not None and not port.structured.packed):
                continue
            bits = _bit_count(port)
            if bits is not None:
                widths.append((port, bits))
        if len({bits for _, bits in widths}) > 1:
            yield Diagnostic(
                message=(
                    f"adHocConnection '{ad_hoc.name}' references different numbers of bits: "
                    + ", ".join(f"{port.label} ({bits} bit{'' if bits == 1 else 's'})" for port, bits in widths)
                ),
                severity=Severity.ERROR,
                location=f"{linked.vlnv}/{ad_hoc.name}",
                rule_id="SCR 6.24",
                rule_name="AdHocPortWidthsMatch",
            )


@rule(
    id="SCR 6.25",
    table="B.6",
    name="TiedValueDefaultHasDefault",
    single_doc_check=False,
    post_config=False,
    description="All ports references in an ad hoc connection that has a tiedValue of default shall have a default value defined.",
)
def _check_tied_default_has_default(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """A wire (sub)port has a default value when one of its drivers has a defaultValue: a
    clockDriver or a singleShotDriver gives none. A structured or transactional (sub)port has no
    drivers of its own and is left to other rules, as is a reference that does not resolve.
    """
    for ad_hoc, ports in _ad_hoc_ports(linked):
        if ad_hoc.tied_value is None or ad_hoc.tied_value.value.strip() != "default":
            continue
        for port in ports:
            if port.wire is None:
                continue
            drivers = port.wire.drivers
            if any(driver.default_value is not None for driver in drivers):
                continue
            why = (
                "it has no driver"
                if not drivers
                else "its driver is a clockDriver or singleShotDriver, not a defaultValue"
                if len(drivers) == 1
                else "none of its drivers has a defaultValue"
            )
            yield Diagnostic(
                message=(
                    f"adHocConnection '{ad_hoc.name}' ties {port.label} to its default value "
                    f"(tiedValue default), but {why}"
                ),
                severity=Severity.ERROR,
                location=f"{linked.vlnv}/{ad_hoc.name}",
                rule_id="SCR 6.25",
                rule_name="TiedValueDefaultHasDefault",
            )


@rule(
    id="SCR 6.26",
    table="B.6",
    name="ViewlessComponentRestriction",
    single_doc_check=True,
    post_config=True,
    description="A component without views shall contain only phantom ports.",
)
def _check_viewless_component_has_only_phantom_ports(subject: object) -> Iterator[Diagnostic]:
    """Checked on each component document: views and ports are not configurable, so the linked
    design adds nothing. A wire port is phantom by its direction, a transactional one by its
    initiative, a struct or union by its direction and an interface by its phantom attribute.
    """
    if not isinstance(subject, ipxact.Component) or subject.model is None or subject.model.views:
        return
    ports = [port.name for port in subject.model.ports if not _phantom(port)]
    if ports:
        yield Diagnostic(
            message=(
                f"component has no views, but its port{'s' if len(ports) > 1 else ''} "
                f"{', '.join(repr(p) for p in ports)} {'are' if len(ports) > 1 else 'is'} not phantom: "
                f"a component without views shall contain only phantom ports"
            ),
            severity=Severity.ERROR,
            location=str(subject.vlnv),
            rule_id="SCR 6.26",
            rule_name="ViewlessComponentRestriction",
        )


stub(
    id="SCR 6.27",
    table="B.6",
    name="VirtualComponentRestriction",
    single_doc_check=True,
    post_config=True,
    description="If isVirtual is true in a componentInstantiation element, then views referencing that componentInstantiation shall contain only phantom ports.",
)

@rule(
    id="SCR 6.28",
    table="B.6",
    name="StructuredDirectionMatch",
    single_doc_check=True,
    post_config=False,
    description="All values of all direction elements contained within wire, structured, and union elements within a structured element shall be equal.",
)
def _check_structured_directions_match(document: object) -> Iterator[Diagnostic]:
    """Checked for each struct or union that is not inside another one: a port's, or a subPort's
    of an interface. Its own direction and those of the wire, struct and union subPorts inside it,
    at every level, shall be equal; a struct or union without a direction element adds none. An
    interface has no direction element, so the subPorts of an interface, e.g. the signals of a
    SystemVerilog modport, are not compared with each other; a struct or union among them is
    checked on its own. One diagnostic per struct or union.
    """
    if not isinstance(document, ipxact.Component) or document.model is None:
        return

    def directions(path: str, structured: ipxact.StructuredPort) -> Iterator[Tuple[str, ipxact.Direction]]:
        if structured.direction is not None:
            yield path, structured.direction
        for sub_port in structured.sub_ports:
            sub_path = f"{path}.{sub_port.name}"
            if sub_port.wire is not None:
                yield sub_path, sub_port.wire.direction
            elif sub_port.structured is not None and sub_port.structured.struct_type != "interface":
                yield from directions(sub_path, sub_port.structured)

    def scopes(path: str, structured: ipxact.StructuredPort) -> Iterator[Tuple[str, ipxact.StructuredPort]]:
        if structured.struct_type != "interface":
            yield path, structured
            return
        for sub_port in structured.sub_ports:
            if sub_port.structured is not None:
                yield from scopes(f"{path}.{sub_port.name}", sub_port.structured)

    for port in document.model.ports:
        if port.structured is None:
            continue
        for path, structured in scopes(port.name, port.structured):
            by_direction: Dict[str, List[str]] = {}
            for where, direction in directions(path, structured):
                by_direction.setdefault(direction.value, []).append(f"'{where}'")
            if len(by_direction) < 2:
                continue
            yield Diagnostic(
                message=(
                    f"structured port '{path}' is a {structured.struct_type} whose directions differ: "
                    + "; ".join(f"{d} for {', '.join(paths)}" for d, paths in by_direction.items())
                    + ". All shall be equal"
                ),
                severity=Severity.ERROR,
                location=f"{document.vlnv}/{path}",
                rule_id="SCR 6.28",
                rule_name="StructuredDirectionMatch",
            )


stub(
    id="SCR 6.29",
    table="B.6",
    name="isIOPresence",
    single_doc_check=True,
    post_config=False,
    description="The isIO element shall only be present on a subPort contained within a structured element that has an interface element.",
)

stub(
    id="SCR 6.30",
    table="B.6",
    name="PowerConstraintRangeRequirement",
    single_doc_check=True,
    post_config=False,
    description="The bits referenced by a powerConstraint range element must exist within the containing wire port.",
)

stub(
    id="SCR 6.31",
    table="B.6",
    name="PowerConstraintOverlap",
    single_doc_check=True,
    post_config=True,
    description="The bits referenced by different powerConstraint range elements within the same port shall not overlap.",
)

stub(
    id="SCR 6.32",
    table="B.6",
    name="AnalogDefaultValueCount",
    single_doc_check=True,
    post_config=True,
    description=(
        "The defaultValue within a driver element of an analog port defined as a vector "
        "shall be defined as a realVectorExpression and the number of elements of the "
        "default value should match the width of the port."
    ),
)


def _connecting_logical_ports(abstraction_type: ipxact.AbstractionType, excluded: FrozenSet[str]) -> FrozenSet[str]:
    """The logical ports the port maps of `abstraction_type` map, for SCR 6.33. An informative port
    map connects nothing (6.7.3.2 d), and neither does one of a physical port the interface excludes
    (excludePort: treated as if it were not in the port maps, 7.4.2). A logicalTieOff maps its
    logical port.
    """
    return frozenset(
        port_map.logical_port
        for port_map in abstraction_type.port_maps
        if not port_map.is_informative and port_map.physical_port not in excluded
    )


@rule(
    id="SCR 6.33",
    table="B.6",
    name="matchPorts",
    single_doc_check=False,
    post_config=True,
    description=(
        "If the abstraction definition referenced by a bus or abstraction interface specifies, "
        "for a port, mapped in the bus-interface a match value of true the bus interface can "
        "only be connected to a bus-interface which maps this same port."
    ),
)
def _check_match_ports(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked for every two interfaces of an interconnection, hierInterfaces included: a logical
    port with match that one maps, in an abstractionType whose abstraction definition is in the
    library, shall be mapped by the other, in any of its abstractionTypes. Ports are matched by
    logical name, so the two need not reference the same abstraction definition. Monitor
    interconnections and abstractor interfaces are not checked.
    """
    for interconnection in linked.interconnections:
        ends = [
            (
                f"bus interface '{e.bus_interface.name}' of component instance '{e.instance.instance_name}'",
                e.bus_interface,
                frozenset(p.value for p in getattr(e.source, "exclude_ports", [])),
            )
            for e in interconnection.endpoints
        ] + [
            (f"hierInterface '{h.bus_interface.name}'", h.bus_interface, frozenset())
            for h in interconnection.hier_interfaces
        ]
        mapped = [
            frozenset().union(*(_connecting_logical_ports(t, excluded) for t in bus_interface.abstraction_types))
            for _, bus_interface, excluded in ends
        ]
        reported = set()
        for i, (label, bus_interface, excluded) in enumerate(ends):
            for abstraction_type in bus_interface.abstraction_types:
                definition = linked.library.get_abstraction_definition(abstraction_type.abstraction_ref.vlnv)
                if definition is None:
                    continue  # SCR 1.2's to report
                matched = {p.logical_name for p in definition.ports if p.match}
                for logical_port in sorted(matched & _connecting_logical_ports(abstraction_type, excluded)):
                    for j, (other_label, _, _) in enumerate(ends):
                        if j == i or logical_port in mapped[j] or (i, j, logical_port) in reported:
                            continue
                        reported.add((i, j, logical_port))
                        yield Diagnostic(
                            message=(
                                f"interconnection '{interconnection.name}' connects {label}, which maps "
                                f"logical port '{logical_port}', to {other_label}, which does not, but "
                                f"abstraction definition {definition.vlnv} sets match on '{logical_port}'"
                            ),
                            severity=Severity.ERROR,
                            location=f"{linked.vlnv}/{interconnection.name}",
                            rule_id="SCR 6.33",
                            rule_name="matchPorts",
                        )


stub(
    id="SCR 6.34",
    table="B.6",
    name="allBits",
    single_doc_check=False,
    post_config=True,
    description=(
        "If an abstraction definition port has a width defined with allBits set, any bus "
        "interface containing a port map referencing that port shall map all the bits of that "
        "port; i.e., every bit in the range [width-1:0] shall be mapped precisely once in the "
        "port maps of that bus interface."
    ),
)

stub(
    id="SCR 6.35",
    table="B.6",
    name="busDefinitionExtendsDirectConnection",
    single_doc_check=False,
    post_config=False,
    description="If bus definition A extends bus definition B, then bus definition A cannot specify a different value for directConnection.",
)

stub(
    id="SCR 6.36",
    table="B.6",
    name="busDefinitionExtendsBroadcast",
    single_doc_check=False,
    post_config=False,
    description="If bus definition A extends bus definition B, then bus definition A cannot specify a different value for broadcast.",
)

stub(
    id="SCR 6.37",
    table="B.6",
    name="busDefinitionExtendsIsAddressable",
    single_doc_check=False,
    post_config=False,
    description="If bus definition A extends bus definition B, then bus definition A cannot specify a different value for isAddressable.",
)

stub(
    id="SCR 6.38",
    table="B.6",
    name="busDefinitionExtendsMaxInitiators",
    single_doc_check=False,
    post_config=True,
    description="If bus definition A extends bus definition B, then bus definition A cannot specify a higher number for maxInitiators.",
)

stub(
    id="SCR 6.39",
    table="B.6",
    name="busDefinitionExtendsMaxTargets",
    single_doc_check=False,
    post_config=True,
    description="If bus definition A extends bus definition B, then bus definition A cannot specify a higher number for maxTargets.",
)

stub(
    id="SCR 6.40",
    table="B.6",
    name="busDefinitionExtendsSystemGroupNames",
    single_doc_check=False,
    post_config=False,
    description="If bus definition A extends bus definition B, then bus definition A can only add new group names.",
)

stub(
    id="SCR 6.41",
    table="B.6",
    name="abstractionDefinitionPortExtendsQualifiers",
    single_doc_check=False,
    post_config=False,
    description="If a port in abstraction definition A extends a port in abstraction definition B, then the extending port in abstraction definition A cannot specify different qualifiers.",
)

stub(
    id="SCR 6.42",
    table="B.6",
    name="abstractionDefinitionPortExtendsDirection",
    single_doc_check=False,
    post_config=False,
    description="If a port in abstraction definition A extends a port in abstraction definition B, then the extending port in abstraction definition A cannot specify a different direction.",
)

stub(
    id="SCR 6.43",
    table="B.6",
    name="abstractionDefinitionPortExtendsInitiative",
    single_doc_check=False,
    post_config=False,
    description="If a port in abstraction definition A extends a port in abstraction definition B, then the extending port in abstraction definition A cannot specify a different initiative.",
)

stub(
    id="SCR 6.44",
    table="B.6",
    name="abstractionDefinitionPortExtendsKind",
    single_doc_check=False,
    post_config=False,
    description="If a port in abstraction definition A extends a port in abstraction definition B, then the extending port in abstraction definition A cannot specify a different kind.",
)

stub(
    id="SCR 6.45",
    table="B.6",
    name="abstractionDefinitionPortExtendsBusWidth",
    single_doc_check=False,
    post_config=True,
    description="If a port in abstraction definition A extends a port in abstraction definition B, then the extending port in abstraction definition A cannot specify a different busWidth.",
)

stub(
    id="SCR 6.46",
    table="B.6",
    name="abstractionDefinitionPortExtendsProtocol",
    single_doc_check=False,
    post_config=False,
    description="If a port in abstraction definition A extends a port in abstraction definition B, then the extending port in abstraction definition A cannot specify a different protocol.",
)

stub(
    id="SCR 6.47",
    table="B.6",
    name="abstractionDefinitionPacketFieldEarlierWidth",
    single_doc_check=True,
    post_config=False,
    description="If a packetField width expression uses $ipxact_packetfield_value(), then the referenced packetField must be earlier in the packet.",
)

stub(
    id="SCR 6.48",
    table="B.6",
    name="abstractionDefinitionPacketFieldValueFits",
    single_doc_check=True,
    post_config=False,
    description="If a packetField value is specified, then the expression must have the same number of bits as the width of that packetField.",
)

stub(
    id="SCR 6.49",
    table="B.6",
    name="abstractionDefinitionPacketFieldFixedOpcode",
    single_doc_check=True,
    post_config=False,
    description="If a packetField has the isOpcode qualifier, then it must have a fixed value.",
)

@rule(
    id="SCR 6.50",
    table="B.6",
    name="WireAndStructuredPortConnection",
    single_doc_check=False,
    post_config=False,
    description=(
        "Wire and structured ports shall be connected together (by an ad hoc connection or "
        "through an interconnection) only if they are compatible. The following definitions "
        "apply here: a) Two wire (subports) are compatible b) A wire (sub)port and a "
        "structured (sub)port are compatible if the structured port is packed c) Two "
        "structured (sub)ports are compatible if they both are packed d) Two structured "
        "(sub)ports are compatible if they both are unpacked and have the same type, i.e., 1) "
        "they are both a struct, or both a union, or both an interface, and 2) they both have "
        "the same typeName, typeDefinition, and typeParameters."
    ),
)
def _check_wire_and_structured_port_connections(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checks the connections _connections() finds between two wire or structured (sub)ports.
    Transactional ports are left to SCR 6.22, and the bit widths of packed connections to
    SCR 6.24.
    """
    for connection in _connections(linked):
        a, b = connection.a, connection.b
        if a.transactional is not None or b.transactional is not None:
            continue
        detail = _incompatibility(a, b)
        if detail is None:
            continue
        yield Diagnostic(
            message=(
                f"{connection.how} connects {a.label} ({_describe(a)}) and {b.label} ({_describe(b)})"
                f"{connection.through}, which are not compatible{detail}"
            ),
            severity=Severity.ERROR,
            location=connection.location,
            rule_id="SCR 6.50",
            rule_name="WireAndStructuredPortConnection",
        )


stub(
    id="SCR 6.51",
    table="B.6",
    name="constrainedRefArrayAndVectorId",
    single_doc_check=True,
    post_config=True,
    description="A constrained attribute in a typeName element shall reference arrayId and vectorId attribute values of elements that are contained in the encapsulating port.",
)

stub(
    id="SCR 6.52",
    table="B.6",
    name="structuredViewRefsAreConsistent",
    single_doc_check=True,
    post_config=False,
    description="viewRef elements in subPort wireTypeDef and structPortTypeDef elements shall reference the same views as the encapsulating structured port structPortTypeDef viewRef elements.",
)

stub(
    id="SCR 6.53",
    table="B.6",
    name="isIoPortEquivalenceClass",
    single_doc_check=False,
    post_config=True,
    description="In a structured interface port connection equivalence class, all subPorts with attribute isIO set to true that are named the same, shall have the same port equivalence class.",
)

stub(
    id="SCR 6.54",
    table="B.6",
    name="structPortParamValuesAreEqual",
    single_doc_check=False,
    post_config=True,
    description="All the configured structured interface port parameters defined on the component instances that contribute to a structured interface port connection equivalence class shall resolve to the same value.",
)

stub(
    id="SCR 6.55",
    table="B.6",
    name="partSelectIndices",
    single_doc_check=False,
    post_config=True,
    description="The indices of a partSelect element applied to a port reference shall select elements in the dimensions of that referenced port.",
)

@rule(
    id="SCR 6.56",
    table="B.6",
    name="partSelectRangeOnLeaves",
    single_doc_check=False,
    post_config=True,
    description="In a reference to a structured port, explicit partSelect or implicit range element shall be applied only to the leave ports in the port reference.",
)
def _check_part_selects_on_leaves(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """The text's "leave ports" is read as leaf ports: the (sub)port a reference's path ends at. So a
    partSelect may be on the last subPortReference, or on the reference itself, which then applies
    to that last (sub)port (see _connected_port), but not on both, nor on a subPortReference that is
    not the last. A reference without subPortReferences ends at the port itself. Checked on the
    port maps of the components of the design (see _components) and on the design's adHocConnection
    port references. Only where the partSelects are is checked, so a path that does not resolve is
    checked too; the path is left to the rules about references.
    """
    for component in _components(linked):
        for bus_interface in component.bus_interfaces:
            for abstraction_type in bus_interface.abstraction_types:
                for port_map in abstraction_type.port_maps:
                    if port_map.physical_port is None:
                        continue
                    for problem in _misplaced_part_selects(port_map.physical_port, port_map.sub_port_refs, port_map.part_select):
                        yield Diagnostic(
                            message=(
                                f"busInterface '{bus_interface.name}' ({bus_interface.mode.value}) maps logical port "
                                f"'{port_map.logical_port}' to port '{_path(port_map.physical_port, port_map.sub_port_refs)}' "
                                f"{problem}"
                            ),
                            severity=Severity.ERROR,
                            location=f"{component.vlnv}/{bus_interface.name}",
                            rule_id="SCR 6.56",
                            rule_name="partSelectRangeOnLeaves",
                        )
    for ad_hoc in linked.design.ad_hoc_connections:
        references: List[Tuple[str, Union[ipxact.InternalPortReference, ipxact.ExternalPortReference]]] = [
            (f"{r.component_instance_ref}/", r) for r in ad_hoc.internal_port_references
        ] + [("external port ", r) for r in ad_hoc.external_port_references]
        for owner, reference in references:
            for problem in _misplaced_part_selects(reference.port_ref, reference.sub_port_refs, reference.part_select):
                yield Diagnostic(
                    message=(
                        f"adHocConnection '{ad_hoc.name}' references "
                        f"{owner}{_path(reference.port_ref, reference.sub_port_refs)} {problem}"
                    ),
                    severity=Severity.ERROR,
                    location=f"{linked.vlnv}/{ad_hoc.name}",
                    rule_id="SCR 6.56",
                    rule_name="partSelectRangeOnLeaves",
                )


@rule(
    id="SCR 6.57",
    table="B.6",
    name="noInterfaceInStructOrUnion",
    single_doc_check=True,
    post_config=False,
    description="A structured port or subPort containing a struct or union element shall not have subPort elements that contain an interface element.",
)
def _check_no_interface_in_struct_or_union(document: object) -> Iterator[Diagnostic]:
    if not isinstance(document, ipxact.Component):
        return
    for path, structured in _structured_elements(document):
        if structured.struct_type not in ("struct", "union"):
            continue
        for sub_port in structured.sub_ports:
            if sub_port.structured is not None and sub_port.structured.struct_type == "interface":
                yield Diagnostic(
                    message=(
                        f"structured port '{path}' is a {structured.struct_type}, but its subPort "
                        f"'{sub_port.name}' is an interface"
                    ),
                    severity=Severity.ERROR,
                    location=f"{document.vlnv}/{path}",
                    rule_id="SCR 6.57",
                    rule_name="noInterfaceInStructOrUnion",
                )


@rule(
    id="SCR 6.58",
    table="B.6",
    name="structPortVectorRequiresPacked",
    single_doc_check=True,
    post_config=False,
    description="A structured port cannot contain a vector if the packed attribute is set to false.",
)
def _check_unpacked_struct_port_has_no_vector(document: object) -> Iterator[Diagnostic]:
    """Also checks the structured element of a subPort, which has its own packed attribute."""
    if not isinstance(document, ipxact.Component):
        return
    for path, structured in _structured_elements(document):
        if not structured.packed and structured.vectors:
            yield Diagnostic(
                message=f"structured port '{path}' has a vector, but packed is false",
                severity=Severity.ERROR,
                location=f"{document.vlnv}/{path}",
                rule_id="SCR 6.58",
                rule_name="structPortVectorRequiresPacked",
            )


@rule(
    id="SCR 6.59",
    table="B.6",
    name="structPortInterfaceRequiresUnpacked",
    single_doc_check=True,
    post_config=False,
    description="A structured port cannot contain an interface element if the packed attribute is set to true.",
)
def _check_interface_struct_port_is_unpacked(document: object) -> Iterator[Diagnostic]:
    """Also checks the structured element of a subPort, which has its own packed attribute."""
    if not isinstance(document, ipxact.Component):
        return
    for path, structured in _structured_elements(document):
        if structured.struct_type == "interface" and structured.packed:
            yield Diagnostic(
                # packed defaults to true (6.15.23.2 a), so an interface has to set it to false.
                message=f"structured port '{path}' is an interface, but packed is true (its default)",
                severity=Severity.ERROR,
                location=f"{document.vlnv}/{path}",
                rule_id="SCR 6.59",
                rule_name="structPortInterfaceRequiresUnpacked",
            )
