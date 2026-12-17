"""IEEE 1685-2022 Annex B, Table B.4: Monitor interfaces and monitor interconnections
(6 rules, SCR 4.1-4.6).

All six are implemented: SCR 4.1 to 4.5 are exercised by link.resolver on the monitor
interconnections it resolves, SCR 4.6 by Library on each component. SCR 2.1 reports an interface
that does not resolve; the monitorInterfaces that do resolve are still checked, unless the
monitoredActiveInterface is the one that does not.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, Iterator, List, Optional, Set, Tuple

import ipxact

from ..diagnostics import Diagnostic, Severity
from .registry import rule

if TYPE_CHECKING:
    from ..link.model import LinkedDesign, ResolvedInterfaceEndpoint


_M = ipxact.InterfaceMode


def _label(endpoint: "ResolvedInterfaceEndpoint") -> str:
    return f"{endpoint.instance.instance_name}/{endpoint.bus_interface.name}"


def _a(word: str) -> str:
    return f"an {word}" if word[0] in "aeiou" else f"a {word}"


def _watched(endpoint: "ResolvedInterfaceEndpoint") -> Optional[ipxact.MonitorInterface]:
    """The monitor element of a monitor interface; None for an interface of another mode, which
    SCR 4.2 reports."""
    if endpoint.bus_interface.mode != _M.MONITOR:
        return None
    return endpoint.bus_interface.monitor


@rule(
    id="SCR 4.1",
    table="B.4",
    name="ActiveInterfaceCondition",
    single_doc_check=False,
    post_config=False,
    description=(
        "An activeInterface or monitoredActiveInterface element shall reference an "
        "initiator, target, system, mirroredInitiator, mirroredTarget, or mirroredSystem "
        "interface."
    ),
)
def _check_active_interface_is_not_monitor(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked for the activeInterfaces and monitoredActiveInterfaces that resolved to a bus
    interface: SCR 2.1 reports those that did not."""
    references: List[Tuple[str, str, "ResolvedInterfaceEndpoint"]] = [
        (f"interconnection '{interconnection.name}' activeInterface", interconnection.name, endpoint)
        for interconnection in linked.interconnections
        for endpoint in interconnection.endpoints
    ]
    references += [
        (
            f"monitorInterconnection '{monitor.name}' monitoredActiveInterface",
            monitor.name,
            monitor.monitored_active_interface,
        )
        for monitor in linked.monitor_interconnections
    ]
    for element, name, endpoint in references:
        if endpoint.bus_interface.mode != _M.MONITOR:
            continue
        yield Diagnostic(
            message=(
                f"{element} {_label(endpoint)} references a monitor interface, but it shall "
                f"reference an initiator, target, system, mirroredInitiator, mirroredTarget or "
                f"mirroredSystem interface"
            ),
            severity=Severity.ERROR,
            location=f"{linked.vlnv}/{name}",
            rule_id="SCR 4.1",
            rule_name="ActiveInterfaceCondition",
        )


@rule(
    id="SCR 4.2",
    table="B.4",
    name="MonitorInterfaceCondition",
    single_doc_check=False,
    post_config=False,
    description="The monitorInterface subelements of a monitorInterconnection element shall reference a monitor bus interface.",
)
def _check_monitor_interface_is_monitor(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    for monitor in linked.monitor_interconnections:
        for endpoint in monitor.monitor_interfaces:
            mode = endpoint.bus_interface.mode
            if mode == _M.MONITOR:
                continue
            yield Diagnostic(
                message=(
                    f"monitorInterconnection '{monitor.name}' monitorInterface {_label(endpoint)} "
                    f"is {_a(mode.value)} interface, not a monitor interface"
                ),
                severity=Severity.ERROR,
                location=f"{linked.vlnv}/{monitor.name}",
                rule_id="SCR 4.2",
                rule_name="MonitorInterfaceCondition",
            )


@rule(
    id="SCR 4.3",
    table="B.4",
    name="MonitorModeMustMatch",
    single_doc_check=False,
    post_config=False,
    description=(
        "In a monitorInterconnection element, the value of the interfaceMode of the monitor "
        "interfaces shall match the mode of the monitoredActiveInterface. As a result, all "
        "the monitor interfaces shall have the same interface mode."
    ),
)
def _check_monitor_mode_matches(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """A monitorInterface that is not a monitor interface is SCR 4.2's to report, and a
    monitoredActiveInterface that is one SCR 4.1's."""
    for monitor in linked.monitor_interconnections:
        active = monitor.monitored_active_interface
        active_mode = active.bus_interface.mode
        if active_mode == _M.MONITOR:
            continue
        for endpoint in monitor.monitor_interfaces:
            watched = _watched(endpoint)
            if watched is None or watched.interface_mode == active_mode:
                continue
            yield Diagnostic(
                message=(
                    f"monitorInterconnection '{monitor.name}' monitorInterface {_label(endpoint)} "
                    f"has interfaceMode {watched.interface_mode.value}, but monitoredActiveInterface "
                    f"{_label(active)} is {_a(active_mode.value)} interface"
                ),
                severity=Severity.ERROR,
                location=f"{linked.vlnv}/{monitor.name}",
                rule_id="SCR 4.3",
                rule_name="MonitorModeMustMatch",
            )


@rule(
    id="SCR 4.4",
    table="B.4",
    name="MonitorSystemGroupMatches",
    single_doc_check=False,
    post_config=False,
    description=(
        "A monitor interface shall be connected to a system or mirroredSystem interface only "
        "if it has a group subelement and the value of this element matches the value of the "
        "group subelement of the system or mirroredSystem interface."
    ),
)
def _check_monitor_system_group(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked for each monitor interface whose monitoredActiveInterface is a system or
    mirroredSystem interface."""
    for monitor in linked.monitor_interconnections:
        active = monitor.monitored_active_interface
        bus_interface = active.bus_interface
        system: Optional[ipxact.SystemInterface] = None
        if bus_interface.mode == _M.SYSTEM:
            system = bus_interface.system
        elif bus_interface.mode == _M.MIRRORED_SYSTEM:
            system = bus_interface.mirrored_system
        if system is None:
            continue
        for endpoint in monitor.monitor_interfaces:
            watched = _watched(endpoint)
            if watched is None or watched.group == system.group:
                continue
            found = "has no group" if watched.group is None else f"has group '{watched.group}'"
            yield Diagnostic(
                message=(
                    f"monitorInterconnection '{monitor.name}' connects monitor interface "
                    f"{_label(endpoint)} to {bus_interface.mode.value} interface {_label(active)} "
                    f"(group '{system.group}'), but the monitor interface {found}"
                ),
                severity=Severity.ERROR,
                location=f"{linked.vlnv}/{monitor.name}",
                rule_id="SCR 4.4",
                rule_name="MonitorSystemGroupMatches",
            )


@rule(
    id="SCR 4.5",
    table="B.4",
    name="InterfaceAppearsOnce",
    single_doc_check=False,
    post_config=True,
    description=(
        "A particular componentInstanceRef/busRef combination shall appear in only one "
        "monitorInterconnection element. This applies to both monitor and active interfaces; "
        "however, a single monitorInterconnection element can connect an active interface to "
        "many monitor interfaces. The same active interface can also appear in at most one "
        "interconnection element."
    ),
)
def _check_monitor_interfaces_appear_once(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked on the design's monitorInterconnections as written, resolved or not. That an active
    interface appears in at most one interconnection is SCR 2.3's to report. The elements are
    counted, not their names: two monitorInterconnections with one name are still two."""
    seen: Dict[Tuple[str, str], List[str]] = {}
    for monitor in linked.design.monitor_interconnections:
        references = (monitor.monitored_active_interface, *monitor.monitor_interfaces)
        for key in dict.fromkeys((r.component_instance_ref, r.bus_ref) for r in references):
            seen.setdefault(key, []).append(monitor.name)
    for (instance_ref, bus_ref), names in seen.items():
        if len(names) < 2:
            continue
        yield Diagnostic(
            message=(
                f"component instance '{instance_ref}' bus interface '{bus_ref}' appears in more "
                f"than one monitorInterconnection: {', '.join(names)}"
            ),
            severity=Severity.ERROR,
            location=f"{linked.vlnv}/{instance_ref}/{bus_ref}",
            rule_id="SCR 4.5",
            rule_name="InterfaceAppearsOnce",
        )


@rule(
    id="SCR 4.6",
    table="B.4",
    name="MonitorPortDirRequirement",
    single_doc_check=True,
    post_config=False,
    description=(
        "All ports mapped in a busInterface with a mode of monitor shall have a direction of "
        "in for wire type ports or provides for transactional type ports."
    ),
)
def _check_monitor_port_directions(document: object) -> Iterator[Diagnostic]:
    """Checked for the ports the port maps of a monitor bus interface name, each once per bus
    interface; a port the component does not have is SCR 2.19's to report. The rule names wire
    and transactional ports: a structured port is not checked."""
    if not isinstance(document, ipxact.Component) or document.model is None:
        return
    ports = {port.name: port for port in document.model.ports}
    for bus_interface in document.bus_interfaces:
        if bus_interface.mode != _M.MONITOR:
            continue
        checked: Set[str] = set()
        for abstraction_type in bus_interface.abstraction_types:
            for port_map in abstraction_type.port_maps:
                port = ports.get(port_map.physical_port or "")
                if port is None or port.name in checked:
                    continue
                checked.add(port.name)
                wire, transactional = port.wire, port.transactional
                if wire is not None and wire.direction != ipxact.Direction.IN:
                    found, needed = f"direction {wire.direction.value}", "direction in"
                elif transactional is not None and transactional.initiative != ipxact.Initiative.PROVIDES:
                    found, needed = f"initiative {transactional.initiative.value}", "initiative provides"
                else:
                    continue
                yield Diagnostic(
                    message=(
                        f"monitor bus interface '{bus_interface.name}' maps port '{port.name}', "
                        f"which has {found}, but a port mapped in a monitor interface shall have "
                        f"{needed}"
                    ),
                    severity=Severity.ERROR,
                    location=f"{document.vlnv}/{bus_interface.name}",
                    rule_id="SCR 4.6",
                    rule_name="MonitorPortDirRequirement",
                )
