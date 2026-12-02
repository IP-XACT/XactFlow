"""IEEE 1685-2022 Annex B, Table B.6: Ports (59 rules, SCR 6.1-6.59).

SCR 6.50 is implemented, exercised by link.resolver. Every other rule in this table is
registered via stub() so it is tracked and discoverable through SCR.all_rules(), with no check
logic yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, FrozenSet, Iterator, List, Optional, Sequence, Tuple, Union

import ipxact

from ..diagnostics import Diagnostic, Severity
from ..expressions import ExpressionError, evaluate, parameter_resolver
from .registry import rule, stub

if TYPE_CHECKING:
    from ..link.model import LinkedDesign, LinkedInterconnection


@dataclass
class _ConnectedPort:
    """A wire or structured (sub)port at one end of a connection."""

    label: str
    structured: Optional[ipxact.StructuredPort]  # None for a wire (sub)port
    parameters: List[ipxact.Parameter]  # what its typeParameters may reference


def _connected_port(
    component: ipxact.Component, port: ipxact.Port, sub_port_refs: Sequence[ipxact.SubPortReference], owner: str
) -> Optional[_ConnectedPort]:
    """The (sub)port that `port` and its subPortReference path name, or None if the path does not
    resolve or names a transactional port, which this rule does not cover.
    """
    wire, structured = port.wire, port.structured
    path = [port.name]
    for reference in sub_port_refs:
        sub_port = next(
            (s for s in (structured.sub_ports if structured else []) if s.name == reference.sub_port_ref), None
        )
        if sub_port is None:
            return None  # not this rule's to report
        wire, structured = sub_port.wire, sub_port.structured
        path.append(sub_port.name)
    if wire is None and structured is None:
        return None
    return _ConnectedPort(f"{owner}{'.'.join(path)}", structured, list(component.parameters) + list(port.parameters))


def _parameter_value(parameter: ipxact.Parameter, parameters: List[ipxact.Parameter]) -> Union[int, float, str]:
    # Two components may write one value differently, e.g. 32 and a parameter that is 32. A value
    # that does not evaluate to a number, e.g. a type name, is compared as written.
    try:
        return evaluate(parameter, parameter_resolver(parameters))
    except ExpressionError:
        return parameter.value.value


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
            frozenset(
                (parameter.name, _parameter_value(parameter, port.parameters))
                for parameter in type_def.type_parameters
            ),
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


def _ports_by_name(component: Optional[ipxact.Component]) -> Dict[str, ipxact.Port]:
    if component is None or component.model is None:
        return {}
    return {port.name: port for port in component.model.ports}


def _interconnection_ends(
    linked: "LinkedDesign", interconnection: "LinkedInterconnection"
) -> List[Tuple[str, ipxact.BusInterface, ipxact.Component]]:
    ends = [
        (f"{e.instance.instance_name}/", e.bus_interface, e.instance.component) for e in interconnection.endpoints
    ]
    if linked.component is not None:
        ends += [("external port ", h.bus_interface, linked.component) for h in interconnection.hier_interfaces]
    return ends


def _mapped_ports(
    owner: str, component: ipxact.Component, port_maps: List[ipxact.PortMap]
) -> Dict[str, List[_ConnectedPort]]:
    """The (sub)ports each logical port is mapped to, keyed by logical port name."""
    ports = _ports_by_name(component)
    mapped: Dict[str, List[_ConnectedPort]] = {}
    for port_map in port_maps:
        port = ports.get(port_map.physical_port) if port_map.physical_port is not None else None
        connected = _connected_port(component, port, port_map.sub_port_refs, owner) if port else None
        if connected is not None:
            mapped.setdefault(port_map.logical_port, []).append(connected)
    return mapped

stub(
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

stub(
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

stub(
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

stub(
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

stub(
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

stub(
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

stub(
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

stub(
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

stub(
    id="SCR 6.9",
    table="B.6",
    name="OneWireDriver",
    single_doc_check=False,
    post_config=True,
    description="Only one component port in a port connection equivalence class may have the direction out, unless it is an analog port.",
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

stub(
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

stub(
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

stub(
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

stub(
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

stub(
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

stub(
    id="SCR 6.17",
    table="B.6",
    name="PhysicalPortRangeExists",
    single_doc_check=True,
    post_config=False,
    description="The range of a physicalPort shall be a subset of the range of the referenced port in the component’s model element.",
)

stub(
    id="SCR 6.18",
    table="B.6",
    name="LogicalRangeMatchesPhysical",
    single_doc_check=True,
    post_config=False,
    description="Within any portMap, the sizes of the ranges of the physicalPort and the logicalPort shall be equal.",
)

stub(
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

stub(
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

stub(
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

stub(
    id="SCR 6.23",
    table="B.6",
    name="CantDriveOutputPort",
    single_doc_check=True,
    post_config=True,
    description="A wire port with a direction of out shall not have a driver element.",
)

stub(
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

stub(
    id="SCR 6.25",
    table="B.6",
    name="TiedValueDefaultHasDefault",
    single_doc_check=False,
    post_config=False,
    description="All ports references in an ad hoc connection that has a tiedValue of default shall have a default value defined.",
)

stub(
    id="SCR 6.26",
    table="B.6",
    name="ViewlessComponentRestriction",
    single_doc_check=True,
    post_config=True,
    description="A component without views shall contain only phantom ports.",
)

stub(
    id="SCR 6.27",
    table="B.6",
    name="VirtualComponentRestriction",
    single_doc_check=True,
    post_config=True,
    description="If isVirtual is true in a componentInstantiation element, then views referencing that componentInstantiation shall contain only phantom ports.",
)

stub(
    id="SCR 6.28",
    table="B.6",
    name="StructuredDirectionMatch",
    single_doc_check=True,
    post_config=False,
    description="All values of all direction elements contained within wire, structured, and union elements within a structured element shall be equal.",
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

stub(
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
    """Every two (sub)ports of an adHocConnection are connected together. Through an
    interconnection, following 7.5.5 Rule A, a (sub)port mapped to a logical port is connected to
    the (sub)port the other interface maps to that same logical port. Only port maps of
    abstractionTypes referencing the same abstraction definition are compared, so as not to pair
    logical ports of unrelated abstractions. A reference that does not resolve is left to the
    rules about references (e.g. SCR 13.5), transactional ports to SCR 6.22, and the bit widths
    of packed connections to SCR 6.24.
    """
    for ad_hoc in linked.design.ad_hoc_connections:
        ports = [
            _connected_port(r.instance.component, r.port, r.source.sub_port_refs, f"{r.instance.instance_name}/")
            for r in linked.ad_hoc_connections.get(ad_hoc.name, [])
        ]
        if linked.component is not None:
            ports += [
                _connected_port(linked.component, r.port, r.source.sub_port_refs, "external port ")
                for r in linked.ad_hoc_external_ports.get(ad_hoc.name, [])
            ]
        resolved = [port for port in ports if port is not None]
        for i, a in enumerate(resolved):
            for b in resolved[i + 1:]:
                detail = _incompatibility(a, b)
                if detail is None:
                    continue
                yield Diagnostic(
                    message=(
                        f"adHocConnection '{ad_hoc.name}' connects {a.label} ({_describe(a)}) and "
                        f"{b.label} ({_describe(b)}), which are not compatible{detail}"
                    ),
                    severity=Severity.ERROR,
                    location=f"{linked.vlnv}/{ad_hoc.name}",
                    rule_id="SCR 6.50",
                    rule_name="WireAndStructuredPortConnection",
                )

    for interconnection in linked.interconnections:
        ends = _interconnection_ends(linked, interconnection)
        reported = set()
        for i, (owner_a, bus_interface_a, component_a) in enumerate(ends):
            for owner_b, bus_interface_b, component_b in ends[i + 1:]:
                for abstraction_a in bus_interface_a.abstraction_types:
                    for abstraction_b in bus_interface_b.abstraction_types:
                        if abstraction_a.abstraction_ref.vlnv != abstraction_b.abstraction_ref.vlnv:
                            continue
                        mapped_b = _mapped_ports(owner_b, component_b, abstraction_b.port_maps)
                        mapped_a = _mapped_ports(owner_a, component_a, abstraction_a.port_maps)
                        for logical_port, ports_a in mapped_a.items():
                            for a in ports_a:
                                for b in mapped_b.get(logical_port, []):
                                    detail = _incompatibility(a, b)
                                    if detail is None or (a.label, b.label, logical_port) in reported:
                                        continue
                                    reported.add((a.label, b.label, logical_port))
                                    yield Diagnostic(
                                        message=(
                                            f"interconnection '{interconnection.name}' connects {a.label} "
                                            f"({_describe(a)}) and {b.label} ({_describe(b)}) through logical "
                                            f"port '{logical_port}', which are not compatible{detail}"
                                        ),
                                        severity=Severity.ERROR,
                                        location=f"{linked.vlnv}/{interconnection.name}",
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

stub(
    id="SCR 6.56",
    table="B.6",
    name="partSelectRangeOnLeaves",
    single_doc_check=False,
    post_config=True,
    description="In a reference to a structured port, explicit partSelect or implicit range element shall be applied only to the leave ports in the port reference.",
)

stub(
    id="SCR 6.57",
    table="B.6",
    name="noInterfaceInStructOrUnion",
    single_doc_check=True,
    post_config=False,
    description="A structured port or subPort containing a struct or union element shall not have subPort elements that contain an interface element.",
)

stub(
    id="SCR 6.58",
    table="B.6",
    name="structPortVectorRequiresPacked",
    single_doc_check=True,
    post_config=False,
    description="A structured port cannot contain a vector if the packed attribute is set to false.",
)

stub(
    id="SCR 6.59",
    table="B.6",
    name="structPortInterfaceRequiresUnpacked",
    single_doc_check=True,
    post_config=False,
    description="A structured port cannot contain an interface element if the packed attribute is set to true.",
)
