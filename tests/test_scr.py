"""Tests for the first slice of SCR rules (xactflow.SCR.rules), built from IP-XACT object
model instances constructed directly in Python rather than XML fixtures, since these are
meant to isolate one rule violation at a time.
"""

from pathlib import Path

import ipxact

from xactflow import SCR
from xactflow.link import link
from xactflow.library import Library, LibraryEntry


def _vlnv_ref(vlnv: ipxact.VLNV) -> ipxact.VLNVRef:
    return ipxact.VLNVRef(vlnv.vendor, vlnv.library, vlnv.name, vlnv.version)


def _bus_interface(name, bus_type, mode, abstraction_ref=None):
    abstraction_types = []
    if abstraction_ref is not None:
        abstraction_types = [ipxact.AbstractionType(abstraction_ref=_vlnv_ref(abstraction_ref))]
    return ipxact.BusInterface(
        name=name, bus_type=_vlnv_ref(bus_type), mode=mode, abstraction_types=abstraction_types
    )


def _component(vlnv, *bus_interfaces):
    return ipxact.Component(vlnv=vlnv, bus_interfaces=list(bus_interfaces))


def _bus_definition(vlnv, extends=None):
    return ipxact.BusDefinition(
        vlnv=vlnv,
        direct_connection=True,
        is_addressable=False,
        extends=_vlnv_ref(extends) if extends is not None else None,
    )


def _instance(name, component_vlnv):
    return ipxact.ComponentInstance(instance_name=name, component_ref=_vlnv_ref(component_vlnv))


def _active_interface(instance_name, bus_ref):
    return ipxact.ActiveInterface(component_instance_ref=instance_name, bus_ref=bus_ref)


def _interconnection(name, *active_interfaces):
    return ipxact.Interconnection(
        name=name, active_interface=active_interfaces[0], other_active_interfaces=list(active_interfaces[1:])
    )


def _design(vlnv, instances, interconnections):
    return ipxact.Design(
        vlnv=vlnv, component_instances=list(instances), interconnections=list(interconnections)
    )


def _make_library(*documents):
    library = Library()
    for document in documents:
        library.entries[document.vlnv] = LibraryEntry(
            path=Path(f"<test:{document.vlnv}>"), document=document
        )
    return library


BUS_A = ipxact.VLNV("example.org", "bus", "bus_a", "1.0")
BUS_B = ipxact.VLNV("example.org", "bus", "bus_b", "1.0")  # unrelated to BUS_A
BUS_C_EXTENDS_A = ipxact.VLNV("example.org", "bus", "bus_c", "1.0")  # extends BUS_A


def test_scr_1_2_reports_unresolvable_bus_type():
    component_vlnv = ipxact.VLNV("example.org", "ip", "orphan", "1.0")
    component = _component(component_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    library = _make_library(component)  # note: BUS_A's busDefinition is deliberately absent

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("i0", component_vlnv)],
        [],
    )
    linked = link(design, library)

    scr_1_2 = [d for d in linked.diagnostics if d.rule_id == "SCR 1.2"]
    assert len(scr_1_2) == 1
    assert "bif" in scr_1_2[0].message


def test_scr_1_2_is_reported_once_per_component_not_per_instance():
    component_vlnv = ipxact.VLNV("example.org", "ip", "orphan", "1.0")
    bus_interface = _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR)
    bus_interface.abstraction_types = [
        ipxact.AbstractionType(abstraction_ref=ipxact.VLNVRef("example.org", "bus", "missing_rtl", "1.0"))
    ]
    library = _make_library(_component(component_vlnv, bus_interface))

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance(name, component_vlnv) for name in ("u0", "u1", "u2")],
        [],
    )
    linked = link(design, library)

    scr_1_2 = [d for d in linked.diagnostics if d.rule_id == "SCR 1.2"]
    assert [d.location for d in scr_1_2] == ["example.org:ip:orphan:1.0/bif"] * 2  # busType, abstractionRef


def _hierarchical(name, design_vlnv=None, configuration_vlnv=None):
    """A component with a view 'hier' instantiating design_vlnv, or design configuration
    configuration_vlnv."""
    model = ipxact.Model(views=[ipxact.View(name="hier")])
    if design_vlnv is not None:
        model.views[0].design_instantiation_ref = "hier_design"
        model.design_instantiations = [ipxact.DesignInstantiation("hier_design", _vlnv_ref(design_vlnv))]
    else:
        model.views[0].design_configuration_instantiation_ref = "hier_configuration"
        model.design_configuration_instantiations = [
            ipxact.DesignConfigurationInstantiation("hier_configuration", _vlnv_ref(configuration_vlnv))
        ]
    return ipxact.Component(vlnv=ipxact.VLNV("example.org", "ip", name, "1.0"), model=model)


def _scr_1_42(linked):
    return [(d.message, d.location) for d in linked.diagnostics if d.rule_id == "SCR 1.42"]


def test_scr_1_42_reports_a_hierarchy_that_refers_back_to_the_linked_design():
    # The linked design is not in the library, as with a file given to the CLI.
    top = ipxact.VLNV("example.org", "soc", "top", "1.0")
    b_design = ipxact.VLNV("example.org", "soc", "b_design", "1.0")
    c = _hierarchical("c", top)
    b = _hierarchical("b", b_design)
    library = _make_library(c, b, _design(b_design, [_instance("u1", c.vlnv)], []))

    linked = link(_design(top, [_instance("u0", b.vlnv)], []), library)

    assert _scr_1_42(linked) == [
        (
            "the design hierarchy refers back to itself: design example.org:soc:top:1.0 -> instance 'u0' of "
            "component example.org:ip:b:1.0 -> view 'hier': design example.org:soc:b_design:1.0 -> instance 'u1' "
            "of component example.org:ip:c:1.0 -> view 'hier': design example.org:soc:top:1.0",
            "example.org:soc:top:1.0",
        )
    ]


def test_scr_1_42_reports_each_loop_below_once_and_accepts_a_component_used_twice():
    top = ipxact.VLNV("example.org", "soc", "top", "1.0")
    a_design = ipxact.VLNV("example.org", "soc", "a_design", "1.0")
    b_design = ipxact.VLNV("example.org", "soc", "b_design", "1.0")
    b_configuration = ipxact.VLNV("example.org", "soc", "b_configuration", "1.0")
    leaf = _component(ipxact.VLNV("example.org", "ip", "leaf", "1.0"))
    a = _hierarchical("a", a_design)  # instantiated twice, a hierarchy without loops
    b = _hierarchical("b", configuration_vlnv=b_configuration)  # its design instantiates b
    library = _make_library(
        leaf,
        a,
        b,
        _design(a_design, [_instance("l0", leaf.vlnv)], []),
        _design(b_design, [_instance("self", b.vlnv)], []),
        ipxact.DesignConfiguration(vlnv=b_configuration, design_ref=_vlnv_ref(b_design)),
    )
    design = _design(
        top, [_instance("u0", a.vlnv), _instance("u1", a.vlnv), _instance("u2", b.vlnv), _instance("u3", b.vlnv)], []
    )

    linked = link(design, library)

    assert _scr_1_42(linked) == [
        (
            "the design hierarchy refers back to itself: instance 'u2' of component example.org:ip:b:1.0 -> view "
            "'hier': design configuration example.org:soc:b_configuration:1.0 -> design "
            "example.org:soc:b_design:1.0 -> instance 'self' of component example.org:ip:b:1.0",
            "example.org:soc:top:1.0",
        )
    ]

def _rule(diagnostics, rule_id):
    return [(d.message, d.location) for d in diagnostics if d.rule_id == rule_id]


def _abstraction_of(name, bus_type):
    return ipxact.AbstractionDefinition(
        vlnv=ipxact.VLNV("example.org", "bus", name, "1.0"), bus_type=_vlnv_ref(bus_type)
    )


def test_scr_1_12_reports_an_abstraction_of_another_bus():
    abs_of_a = _abstraction_of("abs_of_a", BUS_A)
    abs_of_b = _abstraction_of("abs_of_b", BUS_B)
    component = _component(
        ipxact.VLNV("example.org", "ip", "c", "1.0"),
        _bus_interface("good", BUS_A, ipxact.InterfaceMode.INITIATOR, abs_of_a.vlnv),
        _bus_interface("bad", BUS_A, ipxact.InterfaceMode.INITIATOR, abs_of_b.vlnv),
        _bus_interface("missing", BUS_A, ipxact.InterfaceMode.INITIATOR, ipxact.VLNV("example.org", "bus", "x", "1.0")),
    )
    library = _make_library(component, abs_of_a, abs_of_b, _bus_definition(BUS_A), _bus_definition(BUS_B))

    linked = link(_design(ipxact.VLNV("example.org", "soc", "top", "1.0"), [_instance("u0", component.vlnv)], []), library)

    assert _rule(linked.diagnostics, "SCR 1.12") == [
        (
            "busInterface 'bad' has busType example.org:bus:bus_a:1.0, but its abstraction definition "
            "example.org:bus:abs_of_b:1.0 is an abstraction of example.org:bus:bus_b:1.0",
            "example.org:ip:c:1.0/bad",
        )
    ]


def test_scr_1_2_and_the_typed_rules_split_missing_documents_from_wrong_kinds():
    """Every reference the linked design reaches, missing (SCR 1.2) or naming a document of
    another kind (its typed rule), each from the document that holds it."""
    top = ipxact.VLNV("example.org", "soc", "top", "1.0")
    missing = ipxact.VLNV("example.org", "x", "missing", "1.0")
    abs_ok = _abstraction_of("abs_ok", BUS_A)
    abs_bad_bus = _abstraction_of("abs_bad_bus", abs_ok.vlnv)  # SCR 1.4: busType names an abstraction
    bus_e = _bus_definition(ipxact.VLNV("example.org", "bus", "bus_e", "1.0"), extends=missing)  # SCR 1.2
    component = _component(
        ipxact.VLNV("example.org", "ip", "c", "1.0"),
        _bus_interface("to_bus", BUS_A, ipxact.InterfaceMode.INITIATOR, BUS_A),  # SCR 1.11
        _bus_interface("bad_bus", abs_ok.vlnv, ipxact.InterfaceMode.INITIATOR, abs_bad_bus.vlnv),  # SCR 1.4
        _bus_interface("to_e", bus_e.vlnv, ipxact.InterfaceMode.INITIATOR),
    )
    library = _make_library(component, abs_ok, abs_bad_bus, bus_e, _bus_definition(BUS_A))
    design = _design(top, [_instance("u0", component.vlnv), _instance("u1", BUS_A)], [])  # SCR 1.9
    configuration = ipxact.DesignConfiguration(
        vlnv=ipxact.VLNV("example.org", "soc", "top_cfg", "1.0"), design_ref=_vlnv_ref(component.vlnv)
    )  # SCR 1.5

    linked = link(design, library, design_configuration=configuration)

    found = [(d.rule_id, d.message) for d in linked.diagnostics if d.rule_id and d.rule_id.startswith("SCR 1.")]
    assert sorted(found) == sorted([
        ("SCR 1.9", "componentInstance 'u1' componentRef references example.org:bus:bus_a:1.0, which is a "
         "busDefinition, not a component"),
        ("SCR 1.5", "designConfiguration example.org:soc:top_cfg:1.0 designRef references example.org:ip:c:1.0, "
         "which is a component, not a design"),
        ("SCR 1.11", "busInterface 'to_bus' abstractionRef references example.org:bus:bus_a:1.0, which is a "
         "busDefinition, not an abstractionDefinition"),
        ("SCR 1.4", "busInterface 'bad_bus' busType references example.org:bus:abs_ok:1.0, which is an "
         "abstractionDefinition, not a busDefinition"),
        ("SCR 1.4", "abstractionDefinition example.org:bus:abs_bad_bus:1.0 busType references "
         "example.org:bus:abs_ok:1.0, which is an abstractionDefinition, not a busDefinition"),
        ("SCR 1.2", "busDefinition example.org:bus:bus_e:1.0 extends references example.org:x:missing:1.0, but no "
         "document with that VLNV was found in the library"),
    ])


def test_scr_2_1_reports_bus_ref_typo_on_an_otherwise_resolved_instance():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    bus_def = _bus_definition(BUS_A)
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    b = _component(b_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.TARGET))
    library = _make_library(bus_def, a, b)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "wrong_name"))],
    )
    linked = link(design, library)

    # the interconnection keeps its one resolved endpoint (a0) rather than being dropped
    # entirely; SCR 2.1 reports the typo on b0's side.
    assert len(linked.interconnections) == 1
    resolved_names = {e.instance.instance_name for e in linked.interconnections[0].endpoints}
    assert resolved_names == {"a0"}
    scr_2_1 = [d for d in linked.diagnostics if d.rule_id == "SCR 2.1"]
    assert len(scr_2_1) == 1
    assert "wrong_name" in scr_2_1[0].message


def test_scr_2_2_reports_incompatible_bus_definitions():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    b = _component(b_vlnv, _bus_interface("bif", BUS_B, ipxact.InterfaceMode.TARGET))
    library = _make_library(_bus_definition(BUS_A), _bus_definition(BUS_B), a, b)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif"))],
    )
    linked = link(design, library)

    assert len(linked.interconnections) == 1  # both endpoints resolved, just incompatible
    scr_2_2 = [d for d in linked.diagnostics if d.rule_id == "SCR 2.2"]
    assert len(scr_2_2) == 1


def test_scr_2_2_still_fires_when_another_endpoint_in_the_same_interconnection_fails_to_resolve():
    # A 3-endpoint interconnection where two endpoints resolve but are bus-incompatible, and a
    # third has an unrelated busRef typo: the incompatibility must still be reported, not hidden
    # behind the one broken endpoint.
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    c_vlnv = ipxact.VLNV("example.org", "ip", "c", "1.0")
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    b = _component(b_vlnv, _bus_interface("bif", BUS_B, ipxact.InterfaceMode.TARGET))
    c = _component(c_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.TARGET))
    library = _make_library(_bus_definition(BUS_A), _bus_definition(BUS_B), a, b, c)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv), _instance("c0", c_vlnv)],
        [
            _interconnection(
                "conn0",
                _active_interface("a0", "bif"),
                _active_interface("b0", "bif"),
                _active_interface("c0", "wrong_name"),
            )
        ],
    )
    linked = link(design, library)

    resolved_names = {e.instance.instance_name for e in linked.interconnections[0].endpoints}
    assert resolved_names == {"a0", "b0"}
    scr_2_1 = [d for d in linked.diagnostics if d.rule_id == "SCR 2.1"]
    assert len(scr_2_1) == 1
    scr_2_2 = [d for d in linked.diagnostics if d.rule_id == "SCR 2.2"]
    assert len(scr_2_2) == 1


def test_scr_2_2_allows_bus_definitions_related_by_extends():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    b = _component(b_vlnv, _bus_interface("bif", BUS_C_EXTENDS_A, ipxact.InterfaceMode.TARGET))
    library = _make_library(
        _bus_definition(BUS_A), _bus_definition(BUS_C_EXTENDS_A, extends=BUS_A), a, b
    )

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif"))],
    )
    linked = link(design, library)

    assert [d for d in linked.diagnostics if d.rule_id == "SCR 2.2"] == []


def test_scr_2_3_reports_an_interface_connected_twice_within_one_design():
    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", ipxact.VLNV("example.org", "ip", "a", "1.0")), _instance("b0", ipxact.VLNV("example.org", "ip", "b", "1.0"))],
        [
            _interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif")),
            _interconnection("conn1", _active_interface("a0", "bif"), _active_interface("b0", "bif2")),
        ],
    )

    diagnostics = SCR.run_single_doc_checks(design)

    scr_2_3 = [d for d in diagnostics if d.rule_id == "SCR 2.3"]
    assert len(scr_2_3) == 1
    assert "conn0" in scr_2_3[0].message and "conn1" in scr_2_3[0].message


def test_an_interface_connected_to_itself_is_reported_by_link_not_scr_2_3():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    b = _component(b_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.TARGET))
    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [
            _interconnection("loop", _active_interface("a0", "bif"), _active_interface("a0", "bif")),
            _interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif")),
        ],
    )

    linked = link(design, _make_library(_bus_definition(BUS_A), a, b))

    scr_2_3 = [d.message for d in linked.diagnostics if d.rule_id == "SCR 2.3"]
    assert scr_2_3 == ["component instance 'a0' bus interface 'bif' appears in more than one interconnection: loop, conn0"]
    assert [d.message for d in linked.diagnostics if d.rule_id is None] == [
        "interconnection 'loop' connects component instance 'a0' bus interface 'bif' to itself"
    ]


def test_scr_2_4_reports_initiator_connected_to_initiator():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    b = _component(b_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    library = _make_library(_bus_definition(BUS_A), a, b)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif"))],
    )
    linked = link(design, library)

    scr_2_4 = [d for d in linked.diagnostics if d.rule_id == "SCR 2.4"]
    assert len(scr_2_4) == 1
    assert [d for d in linked.diagnostics if d.rule_id == "SCR 2.5"] == []


def test_scr_2_5_reports_mirrored_target_connected_to_something_other_than_target():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.MIRRORED_TARGET))
    b = _component(b_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    library = _make_library(_bus_definition(BUS_A), a, b)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif"))],
    )
    linked = link(design, library)

    scr_2_5 = [d for d in linked.diagnostics if d.rule_id == "SCR 2.5"]
    assert len(scr_2_5) == 1


def test_initiator_to_target_connection_has_no_mode_diagnostics():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(a_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR))
    b = _component(b_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.TARGET))
    library = _make_library(_bus_definition(BUS_A), a, b)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif"))],
    )
    linked = link(design, library)

    assert linked.diagnostics == []


def _connect_pairs(bus_definition, *pairs):
    """Links a design connecting the bus interfaces of each pair, ((name, mode, group), (name,
    mode, group)), one component per bus interface, all of the one bus definition."""
    components, instances, interconnections = [], [], []
    for index, pair in enumerate(pairs):
        active_interfaces = []
        for name, mode, group in pair:
            bus_interface = _bus_interface("bif", bus_definition.vlnv, mode)
            if mode == ipxact.InterfaceMode.SYSTEM:
                bus_interface.system = ipxact.SystemInterface(group=group)
            if mode == ipxact.InterfaceMode.MIRRORED_SYSTEM:
                bus_interface.mirrored_system = ipxact.SystemInterface(group=group)
            component = _component(ipxact.VLNV("example.org", "ip", name, "1.0"), bus_interface)
            components.append(component)
            instances.append(_instance(name, component.vlnv))
            active_interfaces.append(_active_interface(name, "bif"))
        interconnections.append(_interconnection(f"conn{index}", *active_interfaces))
    design = _design(TOP_DESIGN, instances, interconnections)
    return link(design, _make_library(bus_definition, *components))


def test_scr_2_12_reports_a_direct_initiator_to_target_connection_on_a_bus_without_direct_connection():
    bus = _bus_definition(BUS_A)
    bus.direct_connection = False
    M = ipxact.InterfaceMode
    linked = _connect_pairs(
        bus,
        (("cpu", M.INITIATOR, None), ("ram", M.TARGET, None)),
        (("dma", M.INITIATOR, None), ("xbar", M.MIRRORED_INITIATOR, None)),
    )

    assert _rule(linked.diagnostics, "SCR 2.12") == [
        (
            "interconnection 'conn0' connects initiator cpu/bif directly to target ram/bif, but bus "
            "definition example.org:bus:bus_a:1.0 does not set directConnection to true",
            "example.org:soc:top_design:1.0/conn0",
        )
    ]
    direct = _connect_pairs(_bus_definition(BUS_A), (("cpu", M.INITIATOR, None), ("ram", M.TARGET, None)))
    assert _rule(direct.diagnostics, "SCR 2.12") == []


def test_scr_2_13_reports_a_system_and_a_mirrored_system_interface_of_different_groups():
    M = ipxact.InterfaceMode
    linked = _connect_pairs(
        _bus_definition(BUS_A),
        (("clk_src", M.SYSTEM, "clock"), ("clk_sink", M.MIRRORED_SYSTEM, "reset")),
        (("rst_src", M.MIRRORED_SYSTEM, "reset"), ("rst_sink", M.SYSTEM, "reset")),
    )

    assert _rule(linked.diagnostics, "SCR 2.13") == [
        (
            "interconnection 'conn0' connects system interface clk_src/bif (group 'clock') to "
            "mirrored-system interface clk_sink/bif (group 'reset'), but the groups differ",
            "example.org:soc:top_design:1.0/conn0",
        )
    ]


def test_scr_2_18_reports_an_excluded_port_the_component_does_not_have():
    M = ipxact.InterfaceMode
    cpu = _ported_component(
        "cpu", _wire_port("req"), _wire_port("irq"), bus_interfaces=[_bus_interface("bif", BUS_A, M.INITIATOR)]
    )
    ram = _ported_component("ram", _wire_port("req"), bus_interfaces=[_bus_interface("bif", BUS_A, M.TARGET)])
    cpu_end = _active_interface("cpu", "bif")
    cpu_end.exclude_ports = [ipxact.TextValue(value="irq"), ipxact.TextValue(value="ghost")]
    ram_end = _active_interface("ram", "bif")
    ram_end.exclude_ports = [ipxact.TextValue(value="irq")]
    design = _design(
        TOP_DESIGN,
        [_instance("cpu", cpu.vlnv), _instance("ram", ram.vlnv)],
        [_interconnection("conn0", cpu_end, ram_end)],
    )
    linked = link(design, _make_library(_bus_definition(BUS_A), cpu, ram))

    assert [message for message, _ in _rule(linked.diagnostics, "SCR 2.18")] == [
        "interconnection 'conn0' activeInterface cpu/bif excludes port 'ghost', which component "
        "example.org:ip:cpu:1.0 does not have",
        "interconnection 'conn0' activeInterface ram/bif excludes port 'irq', which component "
        "example.org:ip:ram:1.0 does not have",
    ]


def _connection_required(bus_interface):
    bus_interface.connection_required = True
    return bus_interface


def test_scr_2_15_reports_a_required_interface_that_no_interconnection_includes():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(
        a_vlnv,
        _bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR),
        _connection_required(_bus_interface("spare", BUS_A, ipxact.InterfaceMode.TARGET)),
    )
    b = _component(b_vlnv, _bus_interface("bif", BUS_A, ipxact.InterfaceMode.TARGET))
    library = _make_library(_bus_definition(BUS_A), a, b)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif"))],
    )
    linked = link(design, library)

    scr_2_15 = [d for d in linked.diagnostics if d.rule_id == "SCR 2.15"]
    assert len(scr_2_15) == 1
    assert "'spare'" in scr_2_15[0].message and "'a0'" in scr_2_15[0].message
    assert scr_2_15[0].location == "example.org:soc:top:1.0/a0"


def test_scr_2_15_accepts_a_required_interface_in_an_interconnection():
    a_vlnv = ipxact.VLNV("example.org", "ip", "a", "1.0")
    b_vlnv = ipxact.VLNV("example.org", "ip", "b", "1.0")
    a = _component(a_vlnv, _connection_required(_bus_interface("bif", BUS_A, ipxact.InterfaceMode.INITIATOR)))
    b = _component(
        b_vlnv,
        _bus_interface("bif", BUS_A, ipxact.InterfaceMode.TARGET),
        _bus_interface("spare", BUS_A, ipxact.InterfaceMode.TARGET),  # not required, left open
    )
    library = _make_library(_bus_definition(BUS_A), a, b)

    design = _design(
        ipxact.VLNV("example.org", "soc", "top", "1.0"),
        [_instance("a0", a_vlnv), _instance("b0", b_vlnv)],
        [_interconnection("conn0", _active_interface("a0", "bif"), _active_interface("b0", "bif"))],
    )
    linked = link(design, library)

    assert linked.diagnostics == []


def test_scr_2_19_reports_a_port_map_to_a_port_the_component_does_not_have():
    bus_interface = _mapped_bus_interface(
        "bif", ipxact.InterfaceMode.TARGET, ("CLK", "clk_i"), ("DATA", "data_i")
    )
    component = _ported_component("a", _wire_port("clk_i"), bus_interfaces=[bus_interface])

    assert _single_doc(component, "SCR 2.19") == [
        (
            "bus interface 'bif' maps logical port 'DATA' to physical port 'data_i', which the "
            "component does not have",
            "example.org:ip:a:1.0/bif",
        )
    ]


def test_scr_2_19_checks_an_informative_port_map_too():
    bus_interface = _mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("DATA", "data_i"))
    bus_interface.abstraction_types[0].port_maps[0].is_informative = True
    component = _ported_component("a", _wire_port("clk_i"), bus_interfaces=[bus_interface])

    assert len(_single_doc(component, "SCR 2.19")) == 1


def test_scr_2_19_accepts_ports_the_component_has_and_a_logical_tie_off():
    bus_interface = _mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("CLK", "clk_i"))
    bus_interface.abstraction_types[0].port_maps.append(
        ipxact.PortMap(logical_port="EN", logical_tie_off=ipxact.Expression(value="1"))
    )
    component = _ported_component("a", _wire_port("clk_i"), bus_interfaces=[bus_interface])

    assert _single_doc(component, "SCR 2.19") == []


def _bridge_component(*initiator_refs):
    """A component with a target interface 's0' bridged to initiator_refs, an initiator 'm0' and a
    second target 's1'."""
    target = _bus_interface("s0", BUS_A, ipxact.InterfaceMode.TARGET)
    target.target = ipxact.TargetInterface(
        transparent_bridges=[ipxact.TransparentBridge(initiator_ref=ref) for ref in initiator_refs]
    )
    return _component(
        ipxact.VLNV("example.org", "ip", "bridge", "1.0"),
        target,
        _bus_interface("m0", BUS_A, ipxact.InterfaceMode.INITIATOR),
        _bus_interface("s1", BUS_A, ipxact.InterfaceMode.TARGET),
    )


def test_scr_3_6_reports_a_bridge_to_an_interface_that_is_not_an_initiator():
    assert _single_doc(_bridge_component("m0", "s1", "m9"), "SCR 3.6") == [
        (
            "a transparentBridge of bus interface 's0' has initiatorRef 's1', which is a target "
            "interface, not an initiator",
            "example.org:ip:bridge:1.0/s0",
        ),
        (
            "a transparentBridge of bus interface 's0' has initiatorRef 'm9', which is no bus "
            "interface of the component, not an initiator",
            "example.org:ip:bridge:1.0/s0",
        ),
    ]


def test_scr_3_6_checks_the_bridges_of_an_indirect_interface():
    component = _bridge_component("m0")
    component.indirect_interfaces = [
        ipxact.IndirectInterface(
            name="ind",
            indirect_address_ref="addr",
            indirect_data_ref="data",
            transparent_bridges=[ipxact.TransparentBridge(initiator_ref="s1")],
        )
    ]

    assert [location for _, location in _single_doc(component, "SCR 3.6")] == [
        "example.org:ip:bridge:1.0/ind"
    ]


def test_scr_3_6_accepts_a_bridge_to_an_initiator():
    assert _single_doc(_bridge_component("m0"), "SCR 3.6") == []


# SCR 5.3: configurableElementValues of a componentInstance reference its component's parameters.

def _configured(component, **values):
    """A design with one instance 'u0' of component, given values (referenceId: value), linked."""
    instance = ipxact.ComponentInstance(
        instance_name="u0",
        component_ref=ipxact.VLNVRef(
            component.vlnv.vendor,
            component.vlnv.library,
            component.vlnv.name,
            component.vlnv.version,
            config_element_values={name: ipxact.Expression(value) for name, value in values.items()},
        ),
    )
    design = ipxact.Design(vlnv=ipxact.VLNV("example.org", "soc", "top", "1.0"), component_instances=[instance])
    return link(design, _make_library(component))


def _scr_5_3(linked):
    return [d.message for d in linked.diagnostics if d.rule_id == "SCR 5.3"]


def _parameter(name):
    return ipxact.Parameter(name=name, value=ipxact.Expression("8"), parameter_id=f"{name}_ID")


def _parameterized_component():
    """A component with a parameter of its own, one in a bus interface, and a module parameter."""
    bus_interface = _bus_interface("bif", BUS_A, ipxact.InterfaceMode.TARGET)
    bus_interface.parameters = [_parameter("BIF_W")]
    module_parameter = ipxact.ModuleParameter(name="P", value=ipxact.Expression("WIDTH_ID"), parameter_id="P_ID")
    model = ipxact.Model(
        component_instantiations=[ipxact.ComponentInstantiation(name="rtl", module_parameters=[module_parameter])]
    )
    return ipxact.Component(
        vlnv=ipxact.VLNV("example.org", "ip", "leaf", "1.0"),
        bus_interfaces=[bus_interface],
        parameters=[_parameter("WIDTH")],
        model=model,
    )


def test_scr_5_3_accepts_parameters_of_the_component_wherever_they_are():
    assert _scr_5_3(_configured(_parameterized_component(), WIDTH_ID="16", BIF_W_ID="4")) == []


def test_scr_5_3_reports_a_reference_to_no_parameter_of_the_component():
    assert _scr_5_3(_configured(_parameterized_component(), WIDHT_ID="16")) == [
        "configurableElementValue 'WIDHT_ID' of component instance 'u0' does not reference a "
        "configurable element of component example.org:ip:leaf:1.0: no configurable element of the "
        "component has that parameterId"
    ]


def test_scr_5_3_reports_a_reference_to_a_module_parameter():
    assert _scr_5_3(_configured(_parameterized_component(), P_ID="16")) == [
        "configurableElementValue 'P_ID' of component instance 'u0' does not reference a "
        "configurable element of component example.org:ip:leaf:1.0: it is the parameterId of a "
        "parameter in a componentInstantiation or designConfigurationInstantiation, which a "
        "viewConfiguration sets"
    ]


# SCR 6.50: ports connected by an ad hoc connection or through an interconnection.

ABS_A = ipxact.VLNV("example.org", "bus", "bus_a.absDef", "1.0")
ABS_B = ipxact.VLNV("example.org", "bus", "bus_b.absDef", "1.0")
TOP = ipxact.VLNV("example.org", "soc", "top", "1.0")
TOP_DESIGN = ipxact.VLNV("example.org", "soc", "top_design", "1.0")


def _wire_port(name):
    return ipxact.Port(name=name, wire=ipxact.WirePort(direction=ipxact.Direction.IN))


def _structured(struct_type="struct", packed=True, type_name="bus_t", type_parameters=(), sub_ports=()):
    return ipxact.StructuredPort(
        struct_type=struct_type,
        packed=packed,
        sub_ports=list(sub_ports),
        struct_port_type_defs=[ipxact.StructPortTypeDef(type_name=type_name, type_parameters=list(type_parameters))],
    )


def _structured_port(name, **kwargs):
    return ipxact.Port(name=name, structured=_structured(**kwargs))


def _ported_component(name, *ports, bus_interfaces=(), parameters=(), design=None):
    """A component with ports; with design, a top-level one whose 'rtl' view instantiates it."""
    model = ipxact.Model(ports=list(ports))
    if design is not None:
        model.design_instantiations = [ipxact.DesignInstantiation(name="rtl_design", design_ref=_vlnv_ref(design))]
        model.views = [ipxact.View(name="rtl", design_instantiation_ref="rtl_design")]
    return ipxact.Component(
        vlnv=ipxact.VLNV("example.org", "ip", name, "1.0"),
        bus_interfaces=list(bus_interfaces),
        parameters=list(parameters),
        model=model,
    )


def _port_ref(instance_name, port_name, *sub_ports):
    return ipxact.InternalPortReference(
        component_instance_ref=instance_name,
        port_ref=port_name,
        sub_port_refs=[ipxact.SubPortReference(sub_port_ref=s) for s in sub_ports],
    )


def _ad_hoc(name, *references):
    internal = [r for r in references if isinstance(r, ipxact.InternalPortReference)]
    external = [r for r in references if isinstance(r, ipxact.ExternalPortReference)]
    return ipxact.AdHocConnection(name=name, internal_port_references=internal, external_port_references=external)


def _link_ad_hoc(components, *ad_hoc_connections):
    """Links a design instantiating each component once, as u0, u1, ..., with these connections."""
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance(f"u{i}", c.vlnv) for i, c in enumerate(components)],
        ad_hoc_connections=list(ad_hoc_connections),
    )
    return link(design, _make_library(*components))


def _scr_6_50(linked):
    return [d.message for d in linked.diagnostics if d.rule_id == "SCR 6.50"]


def test_scr_6_50_accepts_the_compatible_pairs():
    a = _ported_component(
        "a",
        _wire_port("w"),
        _structured_port("packed_s"),
        _structured_port("packed_u", struct_type="union", type_name="other_t"),
        _structured_port("unpacked_s", packed=False),
    )
    b = _ported_component(
        "b",
        _wire_port("w"),
        _structured_port("packed_s", type_name="other_t"),
        _structured_port("unpacked_s", packed=False),
    )

    linked = _link_ad_hoc(
        [a, b],
        _ad_hoc("wires", _port_ref("u0", "w"), _port_ref("u1", "w")),  # a)
        _ad_hoc("wire_to_packed", _port_ref("u0", "w"), _port_ref("u1", "packed_s")),  # b)
        # c): a different struct type or typeName does not matter when both are packed.
        _ad_hoc("packed", _port_ref("u0", "packed_u"), _port_ref("u1", "packed_s")),
        _ad_hoc("unpacked", _port_ref("u0", "unpacked_s"), _port_ref("u1", "unpacked_s")),  # d)
    )

    assert _scr_6_50(linked) == []


def test_scr_6_50_reports_a_wire_connected_to_an_unpacked_structured_port():
    a = _ported_component("a", _wire_port("w"))
    b = _ported_component("b", _structured_port("s", packed=False))

    linked = _link_ad_hoc([a, b], _ad_hoc("c0", _port_ref("u0", "w"), _port_ref("u1", "s")))

    assert _scr_6_50(linked) == [
        "adHocConnection 'c0' connects u0/w (wire) and u1/s (unpacked struct), which are not compatible"
    ]
    assert [d.location for d in linked.diagnostics if d.rule_id == "SCR 6.50"] == [f"{TOP_DESIGN}/c0"]


def test_scr_6_50_reports_a_packed_structured_port_connected_to_an_unpacked_one():
    a = _ported_component("a", _structured_port("s"))
    b = _ported_component("b", _structured_port("s", packed=False))

    linked = _link_ad_hoc([a, b], _ad_hoc("c0", _port_ref("u0", "s"), _port_ref("u1", "s")))

    assert _scr_6_50(linked) == [
        "adHocConnection 'c0' connects u0/s (packed struct) and u1/s (unpacked struct), which are not compatible"
    ]


def test_scr_6_50_reports_unpacked_ports_of_different_struct_types():
    a = _ported_component("a", _structured_port("s", packed=False))
    b = _ported_component("b", _structured_port("s", struct_type="union", packed=False))

    linked = _link_ad_hoc([a, b], _ad_hoc("c0", _port_ref("u0", "s"), _port_ref("u1", "s")))

    assert _scr_6_50(linked) == [
        "adHocConnection 'c0' connects u0/s (unpacked struct) and u1/s (unpacked union), which are not compatible"
    ]


def test_scr_6_50_reports_unpacked_ports_of_different_type_names_or_parameters():
    def width(value):
        return ipxact.ModuleParameter(name="WIDTH", value=ipxact.Expression(value))

    a = _ported_component(
        "a",
        _structured_port("s", packed=False, type_name="bus_t"),
        _structured_port("p", packed=False, type_parameters=[width("32")]),
    )
    b = _ported_component(
        "b",
        _structured_port("s", packed=False, type_name="other_t"),
        _structured_port("p", packed=False, type_parameters=[width("16")]),
    )

    linked = _link_ad_hoc(
        [a, b],
        _ad_hoc("by_name", _port_ref("u0", "s"), _port_ref("u1", "s")),
        _ad_hoc("by_parameter", _port_ref("u0", "p"), _port_ref("u1", "p")),
    )

    detail = "which are not compatible: their typeName, typeDefinition or typeParameters differ"
    assert _scr_6_50(linked) == [
        f"adHocConnection 'by_name' connects u0/s (unpacked struct) and u1/s (unpacked struct), {detail}",
        f"adHocConnection 'by_parameter' connects u0/p (unpacked struct) and u1/p (unpacked struct), {detail}",
    ]


def test_scr_6_50_compares_type_parameters_by_value():
    # 32, written as is on one side and through a component parameter on the other.
    data_width = ipxact.Parameter(
        name="DATA_W", value=ipxact.Expression("32"), parameter_id="DATA_W_ID", type="int"
    )
    a = _ported_component(
        "a",
        _structured_port(
            "s", packed=False, type_parameters=[ipxact.ModuleParameter(name="WIDTH", value=ipxact.Expression("32"))]
        ),
    )
    b = _ported_component(
        "b",
        _structured_port(
            "s",
            packed=False,
            type_parameters=[ipxact.ModuleParameter(name="WIDTH", value=ipxact.Expression("DATA_W_ID"))],
        ),
        parameters=[data_width],
    )

    linked = _link_ad_hoc([a, b], _ad_hoc("c0", _port_ref("u0", "s"), _port_ref("u1", "s")))

    assert _scr_6_50(linked) == []


def test_scr_6_50_follows_sub_port_references():
    inner = ipxact.SubPort(name="inner", structured=_structured(packed=False, type_name="inner_t"))
    a = _ported_component(
        "a",
        _structured_port(
            "s",
            packed=False,
            sub_ports=[ipxact.SubPort(name="valid", wire=ipxact.WirePort(direction=ipxact.Direction.IN)), inner],
        ),
    )
    b = _ported_component("b", _wire_port("w"))

    linked = _link_ad_hoc(
        [a, b],
        # the subPort, not the unpacked port containing it, is what is connected.
        _ad_hoc("to_wire_sub_port", _port_ref("u0", "s", "valid"), _port_ref("u1", "w")),
        _ad_hoc("to_unpacked_sub_port", _port_ref("u0", "s", "inner"), _port_ref("u1", "w")),
        # a subPort that does not exist is left to the rules about references.
        _ad_hoc("to_missing_sub_port", _port_ref("u0", "s", "typo"), _port_ref("u1", "w")),
    )

    assert _scr_6_50(linked) == [
        "adHocConnection 'to_unpacked_sub_port' connects u0/s.inner (unpacked struct) and u1/w (wire), "
        "which are not compatible"
    ]


def test_scr_6_50_ignores_transactional_ports():
    a = _ported_component(
        "a", ipxact.Port(name="t", transactional=ipxact.TransactionalPort(initiative=ipxact.Initiative.REQUIRES))
    )
    b = _ported_component("b", _structured_port("s", packed=False))

    linked = _link_ad_hoc([a, b], _ad_hoc("c0", _port_ref("u0", "t"), _port_ref("u1", "s")))

    assert _scr_6_50(linked) == []


def test_scr_6_50_checks_an_external_port_reference():
    top = _ported_component("top", _structured_port("s", packed=False), design=TOP_DESIGN)
    a = _ported_component("a", _wire_port("w"))
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv)],
        ad_hoc_connections=[_ad_hoc("c0", _port_ref("u0", "w"), ipxact.ExternalPortReference(port_ref="s"))],
    )

    linked = link(design, _make_library(top, a))

    assert _scr_6_50(linked) == [
        "adHocConnection 'c0' connects u0/w (wire) and external port s (unpacked struct), which are not compatible"
    ]


def _mapped_bus_interface(name, mode, *port_maps, abstraction=ABS_A):
    return ipxact.BusInterface(
        name=name,
        bus_type=_vlnv_ref(BUS_A),
        mode=mode,
        abstraction_types=[
            ipxact.AbstractionType(
                abstraction_ref=_vlnv_ref(abstraction),
                port_maps=[ipxact.PortMap(logical_port=logical, physical_port=physical) for logical, physical in port_maps],
            )
        ],
    )


def _link_interconnection(a, b):
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv), _instance("u1", b.vlnv)],
        interconnections=[_interconnection("ic0", _active_interface("u0", "bif"), _active_interface("u1", "bif"))],
    )
    return link(design, _make_library(a, b))


def test_scr_6_50_reports_ports_connected_through_an_interconnection():
    a = _ported_component(
        "a",
        _structured_port("data", packed=False),
        _wire_port("valid"),
        _wire_port("unmatched"),
        bus_interfaces=[
            _mapped_bus_interface(
                "bif", ipxact.InterfaceMode.INITIATOR, ("DATA", "data"), ("VALID", "valid"), ("ONLY_A", "unmatched")
            )
        ],
    )
    b = _ported_component(
        "b",
        _wire_port("data"),
        _structured_port("valid"),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("DATA", "data"), ("VALID", "valid"))],
    )

    linked = _link_interconnection(a, b)

    # VALID connects a wire to a packed struct; ONLY_A is mapped on one side only, so connects nothing.
    assert _scr_6_50(linked) == [
        "interconnection 'ic0' connects u0/data (unpacked struct) and u1/data (wire) through logical port "
        "'DATA', which are not compatible"
    ]
    assert [d.location for d in linked.diagnostics if d.rule_id == "SCR 6.50"] == [f"{TOP_DESIGN}/ic0"]


def test_scr_6_50_does_not_pair_port_maps_of_different_abstraction_definitions():
    a = _ported_component(
        "a",
        _structured_port("data", packed=False),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.INITIATOR, ("DATA", "data"))],
    )
    b = _ported_component(
        "b",
        _wire_port("data"),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("DATA", "data"), abstraction=ABS_B)],
    )

    assert _scr_6_50(_link_interconnection(a, b)) == []


def test_scr_6_50_checks_the_ports_behind_a_hier_interface():
    top = _ported_component(
        "top",
        _structured_port("data", packed=False),
        bus_interfaces=[_mapped_bus_interface("hbif", ipxact.InterfaceMode.TARGET, ("DATA", "data"))],
        design=TOP_DESIGN,
    )
    a = _ported_component(
        "a",
        _wire_port("data"),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("DATA", "data"))],
    )
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv)],
        interconnections=[
            ipxact.Interconnection(
                name="ic0",
                active_interface=_active_interface("u0", "bif"),
                hier_interfaces=[ipxact.HierInterface(bus_ref="hbif")],
            )
        ],
    )

    linked = link(design, _make_library(top, a))

    assert _scr_6_50(linked) == [
        "interconnection 'ic0' connects u0/data (wire) and external port data (unpacked struct) through "
        "logical port 'DATA', which are not compatible"
    ]


def test_scr_6_50_ignores_an_informative_port_map():
    # an informative port map makes no connection (6.7.3.2 d).
    informative = _mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("DATA", "data"))
    informative.abstraction_types[0].port_maps[0].is_informative = True
    a = _ported_component(
        "a",
        _structured_port("data", packed=False),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.INITIATOR, ("DATA", "data"))],
    )
    b = _ported_component("b", _wire_port("data"), bus_interfaces=[informative])

    assert _scr_6_50(_link_interconnection(a, b)) == []


# SCR 6.22: transactional ports connected by an ad hoc connection or through an interconnection.

I = ipxact.Initiative


def _trans_port(name, initiative=I.REQUIRES, **kwargs):
    return ipxact.Port(name=name, transactional=ipxact.TransactionalPort(initiative=initiative, **kwargs))


def _trans_type_def(type_name="sc_port", width="32", services=()):
    return ipxact.TransTypeDef(
        type_name=type_name,
        type_parameters=[ipxact.ModuleParameter(name="WIDTH", value=ipxact.Expression(width))],
        service_type_defs=[ipxact.ServiceTypeDef(type_name=n, type_name_implicit=implicit) for n, implicit in services],
    )


def _scr_6_22(linked):
    return [d.message for d in linked.diagnostics if d.rule_id == "SCR 6.22"]


def _connect_transactional(a_port, b_port, b_parameters=()):
    a = _ported_component("a", a_port)
    b = _ported_component("b", b_port, parameters=b_parameters)
    return _link_ad_hoc([a, b], _ad_hoc("c0", _port_ref("u0", a_port.name), _port_ref("u1", b_port.name)))


def test_scr_6_22_accepts_compatible_transactional_ports():
    data_width = ipxact.Parameter(name="DATA_W", value=ipxact.Expression("32"), parameter_id="DATA_W_ID", type="int")
    a = _trans_port(
        "t",
        I.REQUIRES,
        kind="tlm_socket",
        bus_width=ipxact.Expression("32"),
        protocol=ipxact.Protocol(protocol_type="tlm"),
        trans_type_defs=[_trans_type_def("sc_port", services=[("tlm_if", False)])],
    )
    b = _trans_port(
        "t",
        I.PROVIDES,
        kind="simple_socket",  # b): both are sockets
        bus_width=ipxact.Expression("DATA_W_ID"),  # c): 32 too
        protocol=ipxact.Protocol(protocol_type="tlm"),
        # f): typeName does not count, and an implicit serviceTypeDef is not checked.
        trans_type_defs=[_trans_type_def("sc_export", width="DATA_W_ID", services=[("tlm_if", False), ("x", True)])],
    )

    assert _scr_6_22(_connect_transactional(a, b, [data_width])) == []


def test_scr_6_22_accepts_both_and_phantom_initiatives():
    for initiative in (I.BOTH, I.PHANTOM):
        assert _scr_6_22(_connect_transactional(_trans_port("t", I.REQUIRES), _trans_port("t", initiative))) == []


def test_scr_6_22_reports_each_incompatibility():
    a = _trans_port(
        "t",
        I.REQUIRES,
        kind="tlm_port",
        bus_width=ipxact.Expression("32"),
        protocol=ipxact.Protocol(protocol_type="tlm"),
        trans_type_defs=[_trans_type_def()],
    )
    b = _trans_port(
        "t", I.REQUIRES, kind="simple_socket", bus_width=ipxact.Expression("64"), protocol=ipxact.Protocol(protocol_type="custom")
    )

    assert _scr_6_22(_connect_transactional(a, b)) == [
        "adHocConnection 'c0' connects u0/t and u1/t, which are not compatible: both have initiative requires; "
        "kinds tlm_port and simple_socket; busWidths 32 and 64; protocolTypes tlm and custom; "
        "only one of them has transTypeDefs"
    ]


def test_scr_6_22_compares_custom_payloads_and_trans_type_defs():
    def port(initiative, payload, width, service):
        return _trans_port(
            "t",
            initiative,
            protocol=ipxact.Protocol(protocol_type="custom", payload=ipxact.Payload(type=payload)),
            trans_type_defs=[_trans_type_def(width=width, services=[(service, False)])],
        )

    linked = _connect_transactional(port(I.REQUIRES, "generic", "32", "tlm_if"), port(I.PROVIDES, "specific", "64", "other_if"))

    assert _scr_6_22(linked) == [
        "adHocConnection 'c0' connects u0/t and u1/t, which are not compatible: their payloads differ; "
        "their transTypeDefs differ in typeParameters or serviceTypeDef typeNames"
    ]


def test_scr_6_22_checks_ports_connected_through_an_interconnection():
    a = _ported_component(
        "a",
        _trans_port("t", I.PROVIDES),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.INITIATOR, ("TLM", "t"))],
    )
    b = _ported_component(
        "b",
        _trans_port("t", I.PROVIDES),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("TLM", "t"))],
    )

    linked = _link_interconnection(a, b)

    assert _scr_6_22(linked) == [
        "interconnection 'ic0' connects u0/t and u1/t through logical port 'TLM', which are not compatible: "
        "both have initiative provides"
    ]
    assert _scr_6_50(linked) == []


# SCR 6.57 to 6.59: the shape of a structured port, checked on the component alone.


def _single_doc(component, rule_id):
    return [(d.message, d.location) for d in SCR.run_single_doc_checks(component) if d.rule_id == rule_id]


def test_scr_6_57_reports_an_interface_sub_port_in_a_struct_or_union():
    interface = ipxact.SubPort(name="intf", structured=_structured(struct_type="interface", packed=False))
    component = _ported_component(
        "a",
        _structured_port("s", sub_ports=[interface]),
        _structured_port("i", struct_type="interface", packed=False, sub_ports=[interface]),  # allowed in an interface
    )

    assert _single_doc(component, "SCR 6.57") == [
        ("structured port 's' is a struct, but its subPort 'intf' is an interface", f"{component.vlnv}/s")
    ]


def test_scr_6_58_reports_a_vector_on_an_unpacked_structured_port_or_sub_port():
    def vectored(packed):
        structured = _structured(packed=packed)
        structured.vectors = [ipxact.Vector(left=ipxact.Expression("7"), right=ipxact.Expression("0"))]
        return structured

    component = _ported_component(
        "a",
        ipxact.Port(name="packed", structured=vectored(True)),
        ipxact.Port(name="unpacked", structured=vectored(False)),
        _structured_port("outer", sub_ports=[ipxact.SubPort(name="inner", structured=vectored(False))]),
    )

    assert _single_doc(component, "SCR 6.58") == [
        ("structured port 'unpacked' has a vector, but packed is false", f"{component.vlnv}/unpacked"),
        ("structured port 'outer.inner' has a vector, but packed is false", f"{component.vlnv}/outer.inner"),
    ]


def test_scr_6_59_reports_a_packed_interface_including_by_default():
    component = _ported_component(
        "a",
        _structured_port("unpacked", struct_type="interface", packed=False),
        _structured_port("by_default", struct_type="interface"),  # packed defaults to true
    )

    assert _single_doc(component, "SCR 6.59") == [
        ("structured port 'by_default' is an interface, but packed is true (its default)", f"{component.vlnv}/by_default")
    ]


def test_scr_6_22_does_not_compare_initiatives_with_a_port_of_the_containing_component():
    # the boundary port exports the inner one, with the same initiative.
    top = _ported_component(
        "top",
        _trans_port("t", I.PROVIDES, kind="tlm_port"),
        bus_interfaces=[_mapped_bus_interface("hbif", ipxact.InterfaceMode.TARGET, ("TLM", "t"))],
        design=TOP_DESIGN,
    )
    a = _ported_component(
        "a",
        _trans_port("t", I.PROVIDES, kind="simple_socket"),
        bus_interfaces=[_mapped_bus_interface("bif", ipxact.InterfaceMode.TARGET, ("TLM", "t"))],
    )
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv)],
        interconnections=[
            ipxact.Interconnection(
                name="ic0", active_interface=_active_interface("u0", "bif"), hier_interfaces=[ipxact.HierInterface(bus_ref="hbif")]
            )
        ],
        ad_hoc_connections=[_ad_hoc("c0", _port_ref("u0", "t"), ipxact.ExternalPortReference(port_ref="t"))],
    )

    linked = link(design, _make_library(top, a))

    # the other cases still apply.
    assert _scr_6_22(linked) == [
        "adHocConnection 'c0' connects u0/t and external port t, which are not compatible: "
        "kinds simple_socket and tlm_port",
        "interconnection 'ic0' connects u0/t and external port t through logical port 'TLM', which are not "
        "compatible: kinds simple_socket and tlm_port",
    ]


# SCR 6.24: the (sub)ports of an ad hoc connection reference the same number of bits.


def _bound(cls, left, right):
    return cls(left=ipxact.Expression(str(left)), right=ipxact.Expression(str(right)))


def _vector_wire(left, right):
    return ipxact.WirePort(direction=ipxact.Direction.IN, vectors=[_bound(ipxact.Vector, left, right)])


def _vector_port(name, left, right, arrays=()):
    return ipxact.Port(
        name=name, wire=_vector_wire(left, right), arrays=[_bound(ipxact.ArrayBound, l, r) for l, r in arrays]
    )


def _selected_ref(instance_name, port_name, range_=None, indices=()):
    reference = _port_ref(instance_name, port_name)
    reference.part_select = ipxact.PartSelect(
        range=ipxact.Range(left=ipxact.Expression(str(range_[0])), right=ipxact.Expression(str(range_[1])))
        if range_
        else None,
        indices=[ipxact.Expression(str(i)) for i in indices],
    )
    return reference


def _scr_6_24(linked):
    return [d.message for d in linked.diagnostics if d.rule_id == "SCR 6.24"]


def test_scr_6_24_accepts_references_of_the_same_width():
    a = _ported_component("a", _vector_port("byte", 7, 0), _wire_port("bit"), _vector_port("wide", 15, 0))
    b = _ported_component("b", _vector_port("byte", 15, 8), _wire_port("bit"), _vector_port("nibble", 3, 0))

    linked = _link_ad_hoc(
        [a, b],
        _ad_hoc("bytes", _port_ref("u0", "byte"), _port_ref("u1", "byte")),  # [7:0] and [15:8]
        _ad_hoc("bits", _port_ref("u0", "bit"), _port_ref("u1", "bit")),  # scalars are one bit
        _ad_hoc("slice", _selected_ref("u0", "wide", range_=(11, 8)), _port_ref("u1", "nibble")),
    )

    assert _scr_6_24(linked) == []


def test_scr_6_24_reports_references_of_different_widths():
    a = _ported_component("a", _vector_port("byte", 7, 0))
    b = _ported_component("b", _vector_port("nibble", 3, 0), _wire_port("bit"))

    linked = _link_ad_hoc(
        [a, b], _ad_hoc("c0", _port_ref("u0", "byte"), _port_ref("u1", "nibble"), _port_ref("u1", "bit"))
    )

    assert _scr_6_24(linked) == [
        "adHocConnection 'c0' references different numbers of bits: u0/byte (8 bits), u1/nibble (4 bits), u1/bit (1 bit)"
    ]
    assert [d.location for d in linked.diagnostics if d.rule_id == "SCR 6.24"] == [f"{TOP_DESIGN}/c0"]


def test_scr_6_24_uses_the_configured_parameter_values_of_an_instance():
    width = ipxact.Parameter(name="WIDTH", value=ipxact.Expression("8"), parameter_id="WIDTH_ID", type="int")
    fifo = _ported_component("fifo", _vector_port("data", "WIDTH_ID-1", 0), parameters=[width])
    source = _ported_component("source", _vector_port("data", 3, 0))
    configured = ipxact.ComponentInstance(
        instance_name="configured",
        component_ref=ipxact.VLNVRef(
            fifo.vlnv.vendor,
            fifo.vlnv.library,
            fifo.vlnv.name,
            fifo.vlnv.version,
            config_element_values={"WIDTH_ID": ipxact.Expression("4")},
        ),
    )
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[configured, _instance("default", fifo.vlnv), _instance("source", source.vlnv)],
        ad_hoc_connections=[
            _ad_hoc("to_configured", _port_ref("source", "data"), _port_ref("configured", "data")),
            _ad_hoc("to_default", _port_ref("source", "data"), _port_ref("default", "data")),
        ],
    )

    linked = link(design, _make_library(fifo, source))

    assert _scr_6_24(linked) == [
        "adHocConnection 'to_default' references different numbers of bits: source/data (4 bits), default/data (8 bits)"
    ]


def test_scr_6_24_counts_packed_structs_unions_and_arrays():
    def member(name, left, right):
        return ipxact.SubPort(name=name, wire=_vector_wire(left, right))

    struct = _structured_port("s", sub_ports=[member("a", 3, 0), member("b", 0, 0)])  # 5 bits
    struct.structured.vectors = [_bound(ipxact.Vector, 1, 0)]  # two of them: 10 bits
    union = _structured_port("u", struct_type="union", sub_ports=[member("a", 3, 0), member("b", 1, 0)])  # 4 bits
    a = _ported_component("a", struct, union, _vector_port("arr", 7, 0, arrays=[(0, 1)]))  # 2 x 8 bits
    b = _ported_component("b", _vector_port("ten", 9, 0), _vector_port("four", 3, 0), _vector_port("byte", 7, 0))

    linked = _link_ad_hoc(
        [a, b],
        _ad_hoc("struct", _port_ref("u0", "s"), _port_ref("u1", "ten")),
        _ad_hoc("union", _port_ref("u0", "u"), _port_ref("u1", "four")),
        _ad_hoc("member", _port_ref("u0", "s", "a"), _port_ref("u1", "four")),
        # an index picks one array element; the vector is left.
        _ad_hoc("element", _selected_ref("u0", "arr", indices=[1]), _port_ref("u1", "byte")),
        _ad_hoc("whole_array", _port_ref("u0", "arr"), _port_ref("u1", "byte")),
    )

    assert _scr_6_24(linked) == [
        "adHocConnection 'whole_array' references different numbers of bits: u0/arr (16 bits), u1/byte (8 bits)"
    ]


def test_scr_6_24_leaves_out_references_of_unknown_width_or_not_covered():
    a = _ported_component(
        "a",
        _structured_port("named_only"),  # packed, but its subPorts are not described
        _structured_port("unpacked", packed=False),
        _vector_port("unresolved", "NO_SUCH_ID", 0),
        _trans_port("t"),
    )
    b = _ported_component("b", _vector_port("byte", 7, 0))

    linked = _link_ad_hoc(
        [a, b],
        *[_ad_hoc(name, _port_ref("u0", name), _port_ref("u1", "byte")) for name in ("named_only", "unpacked", "unresolved", "t")],
    )

    assert _scr_6_24(linked) == []


def test_scr_6_24_checks_an_external_port_reference():
    top = _ported_component("top", _vector_port("data", 7, 0), design=TOP_DESIGN)
    a = _ported_component("a", _vector_port("data", 3, 0))
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv)],
        ad_hoc_connections=[_ad_hoc("c0", _port_ref("u0", "data"), ipxact.ExternalPortReference(port_ref="data"))],
    )

    assert _scr_6_24(link(design, _make_library(top, a))) == [
        "adHocConnection 'c0' references different numbers of bits: u0/data (4 bits), external port data (8 bits)"
    ]


def test_scr_6_22_uses_the_configured_parameter_values_of_an_instance():
    # Annex B (B.2): rules use the configured values, not the XML element values.
    width = ipxact.Parameter(name="WIDTH", value=ipxact.Expression("32"), parameter_id="WIDTH_ID", type="int")
    target = _ported_component("target", _trans_port("t", I.PROVIDES, bus_width=ipxact.Expression("WIDTH_ID")), parameters=[width])
    initiator = _ported_component("initiator", _trans_port("t", I.REQUIRES, bus_width=ipxact.Expression("64")))
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[
            ipxact.ComponentInstance(
                instance_name="u0",
                component_ref=ipxact.VLNVRef(
                    target.vlnv.vendor,
                    target.vlnv.library,
                    target.vlnv.name,
                    target.vlnv.version,
                    config_element_values={"WIDTH_ID": ipxact.Expression("64")},
                ),
            ),
            _instance("u1", initiator.vlnv),
        ],
        ad_hoc_connections=[_ad_hoc("c0", _port_ref("u0", "t"), _port_ref("u1", "t"))],
    )

    assert _scr_6_22(link(design, _make_library(target, initiator))) == []


def test_ports_tied_by_an_ad_hoc_connection_are_not_compared():
    # each port is tied to the value on its own (7.5.2 b), as in Accellera's Leon2 example.
    a = _ported_component("a", _vector_port("byte", 7, 0), _structured_port("s", packed=False))
    b = _ported_component("b", _wire_port("bit"))
    tied = _ad_hoc("logic_zero", _port_ref("u0", "byte"), _port_ref("u0", "s"), _port_ref("u1", "bit"))
    tied.tied_value = ipxact.Expression("0")

    linked = _link_ad_hoc([a, b], tied)

    assert _scr_6_24(linked) == []
    assert _scr_6_50(linked) == []


def _driven_port(name, direction=ipxact.Direction.IN, *drivers):
    return ipxact.Port(name=name, wire=ipxact.WirePort(direction=direction, drivers=list(drivers)))


DEFAULT_0 = ipxact.Driver(default_value=ipxact.Expression("0"))
CLOCK = ipxact.Driver(clock_driver=ipxact.ClockDriver(
    clock_period=ipxact.Expression("10"),
    clock_pulse_offset=ipxact.Expression("0"),
    clock_pulse_value=ipxact.Expression("1"),
    clock_pulse_duration=ipxact.Expression("5"),
))


def test_scr_6_23_reports_an_output_with_a_driver():
    a = _ported_component(
        "a",
        _driven_port("out_driven", ipxact.Direction.OUT, DEFAULT_0),
        _driven_port("out_free", ipxact.Direction.OUT),
        _driven_port("in_driven", ipxact.Direction.IN, DEFAULT_0),
        _driven_port("inout_driven", ipxact.Direction.INOUT, DEFAULT_0),
    )

    assert _single_doc(a, "SCR 6.23") == [
        ("port 'out_driven' has direction out, but has a driver element", "example.org:ip:a:1.0/out_driven")
    ]


def test_scr_6_25_reports_a_port_tied_to_default_without_a_default_value():
    top = _ported_component("top", _driven_port("top_out", ipxact.Direction.OUT), design=TOP_DESIGN)
    a = _ported_component(
        "a",
        _driven_port("has_default", ipxact.Direction.IN, DEFAULT_0),
        _driven_port("no_driver"),
        _driven_port("clocked", ipxact.Direction.IN, CLOCK),
        _driven_port("clock_and_default", ipxact.Direction.IN, CLOCK, DEFAULT_0),
    )
    tied = _ad_hoc(
        "defaults",
        _port_ref("u0", "has_default"),
        _port_ref("u0", "no_driver"),
        _port_ref("u0", "clocked"),
        _port_ref("u0", "clock_and_default"),
        ipxact.ExternalPortReference(port_ref="top_out"),
    )
    tied.tied_value = ipxact.Expression("default")
    valued = _ad_hoc("value", _port_ref("u0", "no_driver"))  # a value, not default: no rule here
    valued.tied_value = ipxact.Expression("1")
    design = ipxact.Design(
        vlnv=TOP_DESIGN, component_instances=[_instance("u0", a.vlnv)], ad_hoc_connections=[tied, valued]
    )

    linked = link(design, _make_library(top, a))

    assert [(d.message, d.location) for d in linked.diagnostics if d.rule_id == "SCR 6.25"] == [
        (
            "adHocConnection 'defaults' ties u0/no_driver to its default value (tiedValue default), but it has "
            "no driver",
            f"{TOP_DESIGN}/defaults",
        ),
        (
            "adHocConnection 'defaults' ties u0/clocked to its default value (tiedValue default), but its driver "
            "is a clockDriver or singleShotDriver, not a defaultValue",
            f"{TOP_DESIGN}/defaults",
        ),
        (
            "adHocConnection 'defaults' ties external port top_out to its default value (tiedValue default), "
            "but it has no driver",
            f"{TOP_DESIGN}/defaults",
        ),
    ]


def _match_abstraction():
    matched = _logical("MATCHED", on_initiator=_on(), on_target=_on())
    matched.match = True
    return _abstraction(matched, _logical("FREE", on_initiator=_on(), on_target=_on()))


def _scr_6_33(a_maps, b_maps, exclude=()):
    """Links u0 (component a, an initiator 'bif' with a_maps) to u1 (component b, a target 'bif'
    with b_maps) through interconnection ic0, u0 excluding the ports in exclude; the SCR 6.33
    messages."""
    a = _ported_component(
        "a", _wire_port("x"), _wire_port("y"), bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR)]
    )
    b = _ported_component(
        "b", _wire_port("x"), _wire_port("y"), bus_interfaces=[_mapped_bus_interface("bif", M.TARGET)]
    )
    a.bus_interfaces[0].abstraction_types[0].port_maps = list(a_maps)
    b.bus_interfaces[0].abstraction_types[0].port_maps = list(b_maps)
    u0 = _active_interface("u0", "bif")
    u0.exclude_ports = [ipxact.TextValue(value=port) for port in exclude]
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv), _instance("u1", b.vlnv)],
        interconnections=[_interconnection("ic0", u0, _active_interface("u1", "bif"))],
    )
    linked = link(design, _make_library(a, b, _match_abstraction()))
    return [d.message for d in linked.diagnostics if d.rule_id == "SCR 6.33"]


def _map(logical_port, physical_port, informative=False):
    return ipxact.PortMap(logical_port=logical_port, physical_port=physical_port, is_informative=informative)


def test_scr_6_33_reports_a_match_port_that_only_one_interface_maps():
    assert _scr_6_33([_map("MATCHED", "x"), _map("FREE", "y")], [_map("FREE", "y")]) == [
        "interconnection 'ic0' connects bus interface 'bif' of component instance 'u0', which maps logical port "
        "'MATCHED', to bus interface 'bif' of component instance 'u1', which does not, but abstraction "
        f"definition {ABS_A} sets match on 'MATCHED'"
    ]


def test_scr_6_33_accepts_a_match_port_both_interfaces_map_and_a_port_without_match():
    assert _scr_6_33([_map("MATCHED", "x"), _map("FREE", "y")], [_map("MATCHED", "x")]) == []


def test_scr_6_33_counts_only_port_maps_that_connect():
    # An informative port map maps nothing; nor does one of a port the interface excludes.
    assert len(_scr_6_33([_map("MATCHED", "x")], [_map("MATCHED", "x", informative=True)])) == 1
    assert _scr_6_33([_map("MATCHED", "x")], [], exclude=["x"]) == []


def test_scr_6_33_checks_a_hier_interface():
    top = _ported_component(
        "top",
        _wire_port("x"),
        bus_interfaces=[_mapped_bus_interface("hbif", M.INITIATOR, ("MATCHED", "x"))],
        design=TOP_DESIGN,
    )
    a = _ported_component(
        "a", _wire_port("x"), bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR, ("FREE", "x"))]
    )
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv)],
        interconnections=[
            ipxact.Interconnection(
                name="ic0",
                active_interface=_active_interface("u0", "bif"),
                hier_interfaces=[ipxact.HierInterface(bus_ref="hbif")],
            )
        ],
    )

    linked = link(design, _make_library(top, a, _match_abstraction()))

    assert [d.message for d in linked.diagnostics if d.rule_id == "SCR 6.33"] == [
        "interconnection 'ic0' connects hierInterface 'hbif', which maps logical port 'MATCHED', to bus interface "
        f"'bif' of component instance 'u0', which does not, but abstraction definition {ABS_A} sets match on "
        "'MATCHED'"
    ]


# SCR 6.5 to 6.8: port maps against the abstraction definition.

M = ipxact.InterfaceMode
D = ipxact.Direction


def _on(direction=None, presence=ipxact.Presence.OPTIONAL):
    return ipxact.WireModeConstraints(presence=presence, direction=direction)


def _logical(name, on_initiator=None, on_target=None, on_system=()):
    return ipxact.AbstractionPort(
        logical_name=name,
        wire=ipxact.WireAbstractionPort(
            on_initiator=on_initiator,
            on_target=on_target,
            on_system=[ipxact.WireSystemConstraints(group=group, constraints=c) for group, c in on_system],
        ),
    )


def _abstraction(*logical_ports):
    return ipxact.AbstractionDefinition(vlnv=ABS_A, bus_type=_vlnv_ref(BUS_A), ports=list(logical_ports))


def _directed_port(name, direction, all_logical_directions_allowed=False):
    return ipxact.Port(
        name=name,
        wire=ipxact.WirePort(direction=direction, all_logical_directions_allowed=all_logical_directions_allowed),
    )


def _link_components(*components, documents=()):
    """Links a design instantiating each component once, as u0, u1, ..., with no connection."""
    design = ipxact.Design(
        vlnv=TOP_DESIGN, component_instances=[_instance(f"u{i}", c.vlnv) for i, c in enumerate(components)]
    )
    return link(design, _make_library(*components, *documents))


def _rules(linked, *rule_ids):
    return [(d.rule_id, d.message) for d in linked.diagnostics if d.rule_id in rule_ids]


DIRECTION_RULES = ("SCR 6.5", "SCR 6.6", "SCR 6.7")
DIRECTIONS = _abstraction(
    _logical("DIN", on_initiator=_on("in"), on_target=_on("out")),
    _logical("DOUT", on_initiator=_on("out"), on_target=_on("in")),
    _logical("BIDIR", on_initiator=_on("inout"), on_target=_on("inout")),
    _logical("FREE", on_initiator=_on(), on_target=_on()),  # no direction: no constraint
)


def test_scr_6_5_to_6_7_accept_the_allowed_directions():
    a = _ported_component(
        "a",
        _directed_port("i", D.IN),
        _directed_port("o", D.OUT),
        _directed_port("io", D.INOUT),
        _directed_port("ph", D.PHANTOM),
        _directed_port("any", D.IN, all_logical_directions_allowed=True),
        bus_interfaces=[
            _mapped_bus_interface(
                "bif", M.INITIATOR, ("DIN", "i"), ("DIN", "io"), ("DOUT", "o"), ("DOUT", "ph"), ("BIDIR", "io"),
                ("BIDIR", "any"), ("FREE", "i"), ("FREE", "o"),
            )
        ],
    )

    assert _rules(_link_components(a, documents=[DIRECTIONS]), *DIRECTION_RULES) == []


def test_scr_6_5_to_6_7_report_a_port_of_another_direction():
    a = _ported_component(
        "a",
        _directed_port("i", D.IN),
        _directed_port("o", D.OUT),
        bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR, ("DIN", "o"), ("DOUT", "i"), ("BIDIR", "o"))],
    )

    linked = _link_components(a, documents=[DIRECTIONS])

    assert _rules(linked, *DIRECTION_RULES) == [
        (
            "SCR 6.5",
            f"busInterface 'bif' (initiator) maps logical port 'DIN' to port 'o', whose direction is out: "
            f"abstraction definition {ABS_A} gives 'DIN' direction in, so the port shall be in, inout or "
            f"phantom, or a wire with allLogicalDirectionsAllowed",
        ),
        (
            "SCR 6.6",
            f"busInterface 'bif' (initiator) maps logical port 'DOUT' to port 'i', whose direction is in: "
            f"abstraction definition {ABS_A} gives 'DOUT' direction out, so the port shall be out, inout or "
            f"phantom, or a wire with allLogicalDirectionsAllowed",
        ),
        (
            "SCR 6.7",
            f"busInterface 'bif' (initiator) maps logical port 'BIDIR' to port 'o', whose direction is out: "
            f"abstraction definition {ABS_A} gives 'BIDIR' direction inout, so the port shall be inout or "
            f"phantom, or a wire with allLogicalDirectionsAllowed",
        ),
    ]
    assert {d.location for d in linked.diagnostics if d.rule_id in DIRECTION_RULES} == {f"{a.vlnv}/bif"}


def test_scr_6_5_reverses_the_direction_of_a_mirrored_interface():
    # DIN is in on a target, so out on a mirroredTarget.
    a = _ported_component(
        "a",
        _directed_port("i", D.IN),
        _directed_port("o", D.OUT),
        bus_interfaces=[
            _mapped_bus_interface("good", M.MIRRORED_TARGET, ("DOUT", "o")),
            _mapped_bus_interface("bad", M.MIRRORED_TARGET, ("DOUT", "i")),
        ],
    )

    assert _rules(_link_components(a, documents=[DIRECTIONS]), *DIRECTION_RULES) == [
        (
            "SCR 6.5",
            f"busInterface 'bad' (mirroredTarget) maps logical port 'DOUT' to port 'i', whose direction is in: "
            f"abstraction definition {ABS_A} gives 'DOUT' direction in, reversed to out as the interface is "
            f"mirrored, so the port shall be out, inout or phantom, or a wire with allLogicalDirectionsAllowed",
        )
    ]


def test_scr_6_5_looks_up_the_on_system_element_of_the_interface_group():
    abstraction = _abstraction(_logical("CLK", on_system=[("clock", _on("in")), ("other", _on("out"))]))
    clock = _mapped_bus_interface("clock", M.SYSTEM, ("CLK", "o"))
    clock.system = ipxact.SystemInterface(group="clock")
    other = _mapped_bus_interface("other", M.SYSTEM, ("CLK", "o"))
    other.system = ipxact.SystemInterface(group="other")
    a = _ported_component("a", _directed_port("o", D.OUT), bus_interfaces=[clock, other])

    assert [r for r, _ in _rules(_link_components(a, documents=[abstraction]), *DIRECTION_RULES)] == ["SCR 6.5"]


def test_scr_6_5_checks_the_containing_component_and_each_component_once():
    a = _ported_component(
        "a", _directed_port("o", D.OUT), bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR, ("DIN", "o"))]
    )
    top = _ported_component(
        "top",
        _directed_port("o", D.OUT),
        bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR, ("DIN", "o"))],
        design=TOP_DESIGN,
    )
    design = ipxact.Design(
        vlnv=TOP_DESIGN, component_instances=[_instance("u0", a.vlnv), _instance("u1", a.vlnv)]
    )

    linked = link(design, _make_library(top, a, DIRECTIONS))

    assert [d.location for d in linked.diagnostics if d.rule_id == "SCR 6.5"] == [f"{a.vlnv}/bif", f"{top.vlnv}/bif"]


REQUIRED = _abstraction(
    _logical("ADDR", on_initiator=_on("out", ipxact.Presence.REQUIRED), on_target=_on("in")),
    _logical("DATA", on_initiator=_on("out", ipxact.Presence.REQUIRED), on_target=_on("in")),
    _logical("OPT", on_initiator=_on("out")),
)


def test_scr_6_8_reports_required_logical_ports_missing_from_a_port_map():
    a = _ported_component(
        "a",
        _directed_port("o", D.OUT),
        bus_interfaces=[
            _mapped_bus_interface("partial", M.INITIATOR, ("OPT", "o")),
            _mapped_bus_interface("mirrored", M.MIRRORED_INITIATOR, ("ADDR", "o")),  # looked up as initiator
            _mapped_bus_interface("complete", M.INITIATOR, ("ADDR", "o"), ("DATA", "o")),
            _mapped_bus_interface("target", M.TARGET, ("OPT", "o")),  # required on initiators only
            _mapped_bus_interface("no_map", M.INITIATOR),  # port maps are optional
        ],
    )
    monitor = _mapped_bus_interface("monitor", M.MONITOR, ("OPT", "o"))
    monitor.monitor = ipxact.MonitorInterface(interface_mode=M.INITIATOR)
    a.bus_interfaces.append(monitor)  # presence does not apply to monitors

    linked = _link_components(a, documents=[REQUIRED])

    assert _rules(linked, "SCR 6.8") == [
        (
            "SCR 6.8",
            f"busInterface 'partial' (initiator) has a port map for abstraction definition {ABS_A}, but does "
            f"not map its required logical ports 'ADDR', 'DATA'",
        ),
        (
            "SCR 6.8",
            f"busInterface 'mirrored' (mirroredInitiator) has a port map for abstraction definition {ABS_A}, "
            f"but does not map its required logical port 'DATA'",
        ),
    ]


# SCR 6.9: one driver per port connection equivalence class.


def _scr_6_9(linked):
    return [d.message for d in linked.diagnostics if d.rule_id == "SCR 6.9"]


def test_scr_6_9_accepts_one_driver():
    a = _ported_component("a", _directed_port("o", D.OUT))
    b = _ported_component("b", _directed_port("i", D.IN), _directed_port("io", D.INOUT))
    c = _ported_component("c", _directed_port("i", D.IN))

    linked = _link_ad_hoc(
        [a, b, c],
        _ad_hoc("c0", _port_ref("u0", "o"), _port_ref("u1", "i")),
        _ad_hoc("c1", _port_ref("u1", "i"), _port_ref("u2", "i"), _port_ref("u1", "io")),
    )

    assert _scr_6_9(linked) == []


def test_scr_6_9_reports_two_drivers_in_one_class():
    # u0/o and u2/o only meet through u1/i, over two ad hoc connections.
    a = _ported_component("a", _directed_port("o", D.OUT))
    b = _ported_component("b", _directed_port("i", D.IN))

    linked = _link_ad_hoc(
        [a, b, a],
        _ad_hoc("c0", _port_ref("u0", "o"), _port_ref("u1", "i")),
        _ad_hoc("c1", _port_ref("u1", "i"), _port_ref("u2", "o")),
    )

    assert _scr_6_9(linked) == [
        "2 ports drive one port connection equivalence class: u0/o (out), u2/o (out); the class holds u0/o, "
        "u1/i, u2/o"
    ]
    assert [d.location for d in linked.diagnostics if d.rule_id == "SCR 6.9"] == [str(TOP_DESIGN)]


def test_scr_6_9_follows_port_maps_and_interconnections():
    a = _ported_component(
        "a", _directed_port("o", D.OUT), bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR, ("D", "o"))]
    )
    b = _ported_component(
        "b", _directed_port("o", D.OUT), bus_interfaces=[_mapped_bus_interface("bif", M.TARGET, ("D", "o"))]
    )

    assert _scr_6_9(_link_interconnection(a, b)) == [
        "2 ports drive one port connection equivalence class: u0/o (out), u1/o (out); the class holds u0/o, u1/o"
    ]


def test_scr_6_9_ignores_analog_ports_and_partial_references():
    analog = _directed_port("o", D.OUT)
    analog.wire.signal_type_defs = [ipxact.SignalTypeDef(signal_type="continuous-conservative")]
    a = _ported_component("a", analog)
    b = _ported_component("b", _directed_port("o", D.OUT), _vector_port("bus", 7, 0))
    b.model.ports[1].wire.direction = D.OUT

    linked = _link_ad_hoc(
        [a, b, b],
        _ad_hoc("analog", _port_ref("u0", "o"), _port_ref("u1", "o")),
        # each drives half of the bus: not one class bit by bit
        _ad_hoc("low", _selected_ref("u1", "bus", range_=(3, 0)), _selected_ref("u2", "bus", range_=(3, 0))),
    )

    assert _scr_6_9(linked) == []


def test_scr_6_9_sees_the_ports_of_the_containing_component_from_inside():
    # An external in port drives the design; an external out port is driven by it.
    a = _ported_component("a", _directed_port("o", D.OUT))
    top = _ported_component("top", _directed_port("in", D.IN), _directed_port("out", D.OUT), design=TOP_DESIGN)
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv), _instance("u1", a.vlnv)],
        ad_hoc_connections=[
            _ad_hoc("exported", _port_ref("u0", "o"), ipxact.ExternalPortReference(port_ref="out")),
            _ad_hoc("conflict", _port_ref("u1", "o"), ipxact.ExternalPortReference(port_ref="in")),
        ],
    )

    assert _scr_6_9(link(design, _make_library(top, a))) == [
        "2 ports drive one port connection equivalence class: u1/o (out), external port in (in, driven from "
        "outside the design); the class holds u1/o, external port in"
    ]


# SCR 6.1 to 6.4, 6.12 and 6.19: more port maps against the abstraction definition.


def test_scr_6_1_reports_a_logical_port_the_abstraction_definition_does_not_define():
    a = _ported_component(
        "a",
        _directed_port("i", D.IN),
        _directed_port("j", D.IN),
        bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR, ("DIN", "i"), ("TYPO", "i"), ("TYPO", "j"))],
    )

    linked = _link_components(a, documents=[DIRECTIONS])

    assert _rules(linked, "SCR 6.1") == [
        (
            "SCR 6.1",
            f"busInterface 'bif' (initiator) maps logical port 'TYPO', which abstraction definition {ABS_A} "
            f"does not define",
        )
    ]


def _transactional_logical(name, on_initiator=None, on_target=None):
    def on(initiative):
        return ipxact.TransactionalModeConstraints(initiative=initiative) if initiative else None

    return ipxact.AbstractionPort(
        logical_name=name,
        transactional=ipxact.TransactionalAbstractionPort(on_initiator=on(on_initiator), on_target=on(on_target)),
    )


INITIATIVE_RULES = ("SCR 6.2", "SCR 6.3", "SCR 6.4")
INITIATIVES = _abstraction(
    _transactional_logical("REQ", on_initiator="requires", on_target="provides"),
    _transactional_logical("PROV", on_initiator="provides"),
    _transactional_logical("BOTH", on_initiator="both"),
)


def test_scr_6_2_to_6_4_accept_the_allowed_initiatives():
    a = _ported_component(
        "a",
        _trans_port("r", I.REQUIRES),
        _trans_port("p", I.PROVIDES),
        _trans_port("b", I.BOTH),
        _trans_port("ph", I.PHANTOM),
        _trans_port("any", I.REQUIRES, all_logical_initiatives_allowed=True),
        bus_interfaces=[
            _mapped_bus_interface(
                "bif", M.INITIATOR, ("REQ", "r"), ("REQ", "b"), ("PROV", "p"), ("PROV", "ph"), ("BOTH", "b"),
                ("BOTH", "any"),
            ),
            _mapped_bus_interface("mirrored", M.MIRRORED_INITIATOR, ("REQ", "p")),  # reversed to provides
        ],
    )

    assert _rules(_link_components(a, documents=[INITIATIVES]), *INITIATIVE_RULES) == []


def test_scr_6_2_to_6_4_report_a_port_of_another_initiative():
    a = _ported_component(
        "a",
        _trans_port("r", I.REQUIRES),
        _trans_port("p", I.PROVIDES),
        bus_interfaces=[
            _mapped_bus_interface("bif", M.INITIATOR, ("REQ", "p"), ("PROV", "r"), ("BOTH", "r")),
            _mapped_bus_interface("mirrored", M.MIRRORED_TARGET, ("REQ", "p")),  # provides, reversed to requires
        ],
    )

    linked = _link_components(a, documents=[INITIATIVES])

    assert _rules(linked, *INITIATIVE_RULES) == [
        (
            "SCR 6.2",
            f"busInterface 'bif' (initiator) maps logical port 'REQ' to port 'p', whose initiative is provides: "
            f"abstraction definition {ABS_A} gives 'REQ' initiative requires, so the port shall be requires, "
            f"both or phantom, or a port with allLogicalInitiativesAllowed",
        ),
        (
            "SCR 6.3",
            f"busInterface 'bif' (initiator) maps logical port 'PROV' to port 'r', whose initiative is requires: "
            f"abstraction definition {ABS_A} gives 'PROV' initiative provides, so the port shall be provides, "
            f"both or phantom, or a port with allLogicalInitiativesAllowed",
        ),
        (
            "SCR 6.3",
            f"busInterface 'mirrored' (mirroredTarget) maps logical port 'REQ' to port 'p', whose initiative is "
            f"provides: abstraction definition {ABS_A} gives 'REQ' initiative provides, reversed to requires as "
            f"the interface is mirrored, so the port shall be requires, both or phantom, or a port with "
            f"allLogicalInitiativesAllowed",
        ),
        (
            "SCR 6.4",
            f"busInterface 'bif' (initiator) maps logical port 'BOTH' to port 'r', whose initiative is requires: "
            f"abstraction definition {ABS_A} gives 'BOTH' initiative both, so the port shall be both or phantom, "
            f"or a port with allLogicalInitiativesAllowed",
        ),
    ]


def _width(expression):
    return ipxact.WireModeConstraints(width=ipxact.Expression(expression))


def _sub_port_map(logical_port, physical_port, *sub_ports):
    port_map = ipxact.PortMap(logical_port=logical_port, physical_port=physical_port)
    port_map.sub_port_refs = [ipxact.SubPortReference(sub_port_ref=s) for s in sub_ports]
    return port_map


def test_scr_6_12_reports_a_wire_logical_port_mapped_to_a_transactional_or_unpacked_port():
    abstraction = _abstraction(
        _logical("WIDE", on_initiator=_width("8"), on_target=_on()),
        _logical("FREE", on_initiator=_on()),
    )
    bif = _mapped_bus_interface(
        "bif",
        M.INITIATOR,
        ("FREE", "t"),  # transactional
        ("WIDE", "packed"),  # packed: allowed
        ("FREE", "unpacked"),  # no width: allowed
        ("WIDE", "unpacked"),
        ("WIDE", "intf"),
    )
    bif.abstraction_types[0].port_maps.append(_sub_port_map("WIDE", "outer", "inner"))
    monitor = _mapped_bus_interface("mon", M.MONITOR, ("WIDE", "unpacked"))
    monitor.monitor = ipxact.MonitorInterface(interface_mode=M.TARGET)  # WIDE has no width on targets
    a = _ported_component(
        "a",
        _trans_port("t"),
        _structured_port("packed", sub_ports=[ipxact.SubPort(name="x", wire=_vector_wire(7, 0))]),
        _structured_port("unpacked", packed=False),
        _structured_port("intf", struct_type="interface", packed=False),
        _structured_port(
            "outer", sub_ports=[ipxact.SubPort(name="inner", structured=_structured(packed=False))]
        ),
        bus_interfaces=[bif, monitor],
    )

    assert [m for _, m in _rules(_link_components(a, documents=[abstraction]), "SCR 6.12")] == [
        "busInterface 'bif' (initiator) maps wire logical port 'FREE' to port 't', which is transactional",
        f"busInterface 'bif' (initiator) maps wire logical port 'WIDE' to port 'unpacked', an unpacked struct, "
        f"though abstraction definition {ABS_A} gives 'WIDE' a width",
        f"busInterface 'bif' (initiator) maps wire logical port 'WIDE' to port 'intf', an interface, though "
        f"abstraction definition {ABS_A} gives 'WIDE' a width",
        f"busInterface 'bif' (initiator) maps wire logical port 'WIDE' to port 'outer.inner', an unpacked "
        f"struct, though abstraction definition {ABS_A} gives 'WIDE' a width",
    ]


def test_scr_6_13_reports_a_transactional_logical_port_mapped_to_a_wire_or_structured_port():
    abstraction = _abstraction(
        _transactional_logical("TLM", on_initiator="requires"), _logical("W", on_initiator=_on())
    )
    a = _ported_component(
        "a",
        _trans_port("t"),
        _wire_port("w"),
        _structured_port("s"),
        bus_interfaces=[
            _mapped_bus_interface(
                "bif",
                M.INITIATOR,
                ("TLM", "t"),  # transactional: allowed
                ("TLM", "w"),
                ("TLM", "s"),
                ("W", "w"),  # a wire logical port: SCR 6.12's
            )
        ],
    )

    assert [m for _, m in _rules(_link_components(a, documents=[abstraction]), "SCR 6.13")] == [
        "busInterface 'bif' (initiator) maps transactional logical port 'TLM' to port 'w', which is a wire "
        "port, not a transactional port",
        "busInterface 'bif' (initiator) maps transactional logical port 'TLM' to port 's', which is a "
        "structured port, not a transactional port",
    ]


def _ranged_map(logical_port, physical_port, left, right):
    port_map = ipxact.PortMap(logical_port=logical_port, physical_port=physical_port)
    port_map.logical_range = _bound(ipxact.Range, left, right)
    return port_map


def test_scr_6_18_reports_a_logical_range_of_another_size_than_the_physical_side():
    selected = _ranged_map("DATA", "d", 7, 0)
    selected.part_select = ipxact.PartSelect(range=_bound(ipxact.Range, 3, 0))
    selected_ok = _ranged_map("DATA", "d", 3, 0)
    selected_ok.part_select = ipxact.PartSelect(range=_bound(ipxact.Range, 7, 4))
    bif = _mapped_bus_interface("bif", M.INITIATOR)
    bif.abstraction_types[0].port_maps = [
        _ranged_map("DATA", "d", 7, 0),  # 8 bits to 8 bits
        _ranged_map("DATA", "d", 0, 7),  # ascending: still 8 bits
        _ranged_map("DATA", "d", 3, 0),
        selected,
        selected_ok,
        _ranged_map("EN", "en", 0, 0),  # 1 bit to a scalar
        ipxact.PortMap(logical_port="DATA", physical_port="d"),  # no logical range: takes the port's size
    ]
    a = _ported_component("a", _vector_port("d", 7, 0), _wire_port("en"), bus_interfaces=[bif])

    assert _single_doc(a, "SCR 6.18") == [
        (
            "busInterface 'bif' (initiator) maps logical range [3:0] of logical port 'DATA' (4 bits) to port "
            "'d' (8 bits): the sizes shall be equal",
            "example.org:ip:a:1.0/bif",
        ),
        (
            "busInterface 'bif' (initiator) maps logical range [7:0] of logical port 'DATA' (8 bits) to part "
            "of port 'd' (4 bits): the sizes shall be equal",
            "example.org:ip:a:1.0/bif",
        ),
    ]


def test_scr_6_18_works_out_the_sizes_with_the_default_values():
    width = ipxact.Parameter(name="W", value=ipxact.Expression("8"), parameter_id="W", type="int")
    bif = _mapped_bus_interface("bif", M.INITIATOR)
    bif.abstraction_types[0].port_maps = [_ranged_map("DATA", "d", 15, 0), _ranged_map("DATA", "d", "W-1", 0)]
    a = _ported_component("a", _vector_port("d", "W-1", 0), bus_interfaces=[bif], parameters=[width])

    assert [m for m, _ in _single_doc(a, "SCR 6.18")] == [
        "busInterface 'bif' (initiator) maps logical range [15:0] of logical port 'DATA' (16 bits) to port "
        "'d' (8 bits): the sizes shall be equal"
    ]


def test_scr_6_19_reports_a_logical_range_outside_the_width():
    abstraction = _abstraction(_logical("DATA", on_initiator=_width("8")), _logical("FREE", on_initiator=_on()))
    bif = _mapped_bus_interface("bif", M.INITIATOR)
    bif.abstraction_types[0].port_maps = [
        _ranged_map("DATA", "d", 7, 0),
        _ranged_map("DATA", "d", 8, 1),
        _ranged_map("FREE", "d", 31, 0),  # no width: no constraint
    ]
    a = _ported_component("a", _vector_port("d", 7, 0), bus_interfaces=[bif])

    assert _rules(_link_components(a, documents=[abstraction]), "SCR 6.19") == [
        (
            "SCR 6.19",
            f"busInterface 'bif' (initiator) maps range [8:1] of logical port 'DATA', which abstraction "
            f"definition {ABS_A} gives a width of 8: the range shall be within [7:0]",
        )
    ]


def test_scr_6_19_uses_the_values_the_abstraction_ref_configures():
    # The width is the abstraction definition's WIDTH, set to 32 by the abstractionRef.
    abstraction = _abstraction(_logical("DATA", on_initiator=_width("WIDTH_ID")))
    abstraction.parameters = [
        ipxact.Parameter(name="WIDTH", value=ipxact.Expression("8"), parameter_id="WIDTH_ID", type="int")
    ]
    bif = _mapped_bus_interface("bif", M.INITIATOR)
    bif.abstraction_types[0] = ipxact.AbstractionType(
        abstraction_ref=ipxact.VLNVRef(
            ABS_A.vendor, ABS_A.library, ABS_A.name, ABS_A.version, config_element_values={"WIDTH_ID": ipxact.Expression("32")}
        ),
        port_maps=[_ranged_map("DATA", "d", 31, 0)],
    )
    a = _ported_component("a", _vector_port("d", 31, 0), bus_interfaces=[bif])

    assert _rules(_link_components(a, documents=[abstraction]), "SCR 6.19") == []


def test_scr_6_20_reports_logical_bits_mapped_twice_in_a_bus_interface():
    informative = _ranged_map("CTRL", "c", 0, 0)
    informative.is_informative = True  # counts too
    bif = _mapped_bus_interface("bif", M.INITIATOR)
    bif.abstraction_types[0].port_maps = [
        _ranged_map("DATA", "d", 7, 0),
        _ranged_map("DATA", "e", 3, 0),  # overlaps [7:0]
        _ranged_map("ADDR", "d", 7, 0),
        _ranged_map("ADDR", "e", 11, 8),  # next to [7:0]: allowed
        ipxact.PortMap(logical_port="SEL", physical_port="d"),  # [7:0], from the port's 8 bits
        _ranged_map("SEL", "e", 0, 3),  # ascending, overlaps [7:0]
        _ranged_map("CTRL", "c", 0, 0),
        informative,
    ]
    other_view = ipxact.AbstractionType(  # another abstractionType is checked on its own
        abstraction_ref=_vlnv_ref(ABS_A), port_maps=[_ranged_map("DATA", "d", 7, 0)]
    )
    bif.abstraction_types.append(other_view)
    a = _ported_component(
        "a", _vector_port("d", 7, 0), _vector_port("e", 3, 0), _wire_port("c"), bus_interfaces=[bif]
    )

    assert [m for m, _ in _single_doc(a, "SCR 6.20")] == [
        "busInterface 'bif' (initiator) maps bits [3:0] of logical port 'DATA', which overlap bits [7:0] it "
        "already maps: a logical bit shall be mapped only once",
        "busInterface 'bif' (initiator) maps bits [0:3] of logical port 'SEL', which overlap bits [7:0] it "
        "already maps: a logical bit shall be mapped only once",
        "busInterface 'bif' (initiator) maps bits [0:0] of logical port 'CTRL', which overlap bits [0:0] it "
        "already maps: a logical bit shall be mapped only once",
    ]


def test_scr_6_20_checks_each_instance_with_its_configured_values():
    # With the default W=4, DATA's two port maps carry [3:0] and [7:4]; an instance with W=2 makes
    # the second [5:2], which overlaps the first.
    width = ipxact.Parameter(name="W", value=ipxact.Expression("4"), parameter_id="W_ID", type="int")
    bif = _mapped_bus_interface("bif", M.INITIATOR)
    bif.abstraction_types[0].port_maps = [
        _ranged_map("DATA", "d", 3, 0),
        _ranged_map("DATA", "e", "W_ID+3", "W_ID"),
    ]
    a = _ported_component(
        "a", _vector_port("d", 3, 0), _vector_port("e", 3, 0), bus_interfaces=[bif], parameters=[width]
    )
    configured = ipxact.ComponentInstance(
        instance_name="configured",
        component_ref=ipxact.VLNVRef(
            a.vlnv.vendor,
            a.vlnv.library,
            a.vlnv.name,
            a.vlnv.version,
            config_element_values={"W_ID": ipxact.Expression("2")},
        ),
    )
    design = ipxact.Design(vlnv=TOP_DESIGN, component_instances=[configured, _instance("default", a.vlnv)])

    assert _single_doc(a, "SCR 6.20") == []
    assert [(d.message, d.location) for d in link(design, _make_library(a)).diagnostics if d.rule_id == "SCR 6.20"] == [
        (
            "component instance 'configured': busInterface 'bif' (initiator) maps bits [5:2] of logical port "
            "'DATA', which overlap bits [3:0] it already maps: a logical bit shall be mapped only once",
            f"{TOP_DESIGN}/configured",
        )
    ]


# SCR 6.14 to 6.16, 6.26, 6.28 and 6.56.


def test_scr_6_14_reports_an_on_system_group_the_bus_definition_does_not_name():
    bus = _bus_definition(BUS_A)
    bus.system_group_names = [ipxact.TextValue("clock")]
    abstraction = _abstraction(
        _logical("CLK", on_system=[("clock", _on("in")), ("reset", _on("in"))]),
        _logical("RST", on_system=[("reset", _on("in")), ("reset", _on("out"))]),  # reported once
        _logical("DATA", on_initiator=_on("out")),
    )
    a = _ported_component("a", bus_interfaces=[_mapped_bus_interface("bif", M.INITIATOR)])
    b = _ported_component("b", bus_interfaces=[_mapped_bus_interface("bif", M.TARGET)])  # same definitions

    linked = _link_components(a, b, documents=[abstraction, bus])

    assert [(d.message, d.location) for d in linked.diagnostics if d.rule_id == "SCR 6.14"] == [
        (
            f"abstraction definition {ABS_A} gives logical port 'CLK' an onSystem element of group 'reset', "
            f"which is not a systemGroupName of bus definition {BUS_A} (it names 'clock')",
            f"{ABS_A}/CLK",
        ),
        (
            f"abstraction definition {ABS_A} gives logical port 'RST' an onSystem element of group 'reset', "
            f"which is not a systemGroupName of bus definition {BUS_A} (it names 'clock')",
            f"{ABS_A}/RST",
        ),
    ]


def test_scr_6_15_reports_a_system_interface_of_a_group_the_bus_definition_does_not_name():
    bus = _bus_definition(BUS_A)
    bus.system_group_names = [ipxact.TextValue("clock"), ipxact.TextValue("reset")]
    a = _component(
        ipxact.VLNV("example.org", "ip", "a", "1.0"),
        _system_of("clk", M.SYSTEM, "clock"),
        _system_of("pwr", M.SYSTEM, "power"),
        _system_of("mirrored", M.MIRRORED_SYSTEM, "power"),  # the rule names the system element only
    )
    no_groups = _component(ipxact.VLNV("example.org", "ip", "b", "1.0"), _system_of("clk", M.SYSTEM, "clock"))
    other_bus = _bus_definition(BUS_B)
    no_groups.bus_interfaces[0].bus_type = _vlnv_ref(BUS_B)

    linked = _link_components(a, no_groups, documents=[bus, other_bus])

    assert [(d.message, d.location) for d in linked.diagnostics if d.rule_id == "SCR 6.15"] == [
        (
            f"busInterface 'pwr' (system) names group 'power', which is not a systemGroupName of bus definition "
            f"{BUS_A} (it names 'clock', 'reset')",
            "example.org:ip:a:1.0/pwr",
        ),
        (
            f"busInterface 'clk' (system) names group 'clock', which is not a systemGroupName of bus definition "
            f"{BUS_B} (it names none)",
            "example.org:ip:b:1.0/clk",
        ),
    ]


def test_scr_6_16_reports_a_logical_port_mapped_where_it_is_illegal():
    illegal = _on(presence=ipxact.Presence.ILLEGAL)
    abstraction = _abstraction(
        _logical("IRQ", on_initiator=illegal, on_target=_on("out"), on_system=[("clock", illegal)]),
        _logical("DATA", on_initiator=_on("out"), on_target=_on("in")),
    )
    tie_off = ipxact.PortMap(logical_port="IRQ", logical_tie_off=ipxact.Expression("0"))
    initiator = _mapped_bus_interface("init", M.INITIATOR, ("IRQ", "o"), ("DATA", "o"))
    initiator.abstraction_types[0].port_maps.append(tie_off)  # reported once per abstractionType
    system = _mapped_bus_interface("sys", M.SYSTEM, ("IRQ", "o"))
    system.system = ipxact.SystemInterface(group="clock")
    monitor = _mapped_bus_interface("mon", M.MONITOR, ("IRQ", "o"))
    monitor.monitor = ipxact.MonitorInterface(interface_mode=M.INITIATOR)  # mode monitor: not checked
    a = _ported_component(
        "a",
        _directed_port("o", D.OUT),
        bus_interfaces=[
            initiator,
            _mapped_bus_interface("mirr", M.MIRRORED_INITIATOR, ("IRQ", "o")),  # looked up as initiator
            _mapped_bus_interface("tgt", M.TARGET, ("IRQ", "o")),  # optional on targets
            system,
            monitor,
        ],
    )

    linked = _link_components(a, documents=[abstraction])

    assert _rules(linked, "SCR 6.16") == [
        ("SCR 6.16", f"busInterface 'init' (initiator) maps logical port 'IRQ', which abstraction definition {ABS_A} makes illegal in onInitiator"),
        (
            "SCR 6.16",
            f"busInterface 'mirr' (mirroredInitiator) maps logical port 'IRQ', which abstraction definition "
            f"{ABS_A} makes illegal in onInitiator, as the interface is mirrored",
        ),
        ("SCR 6.16", f"busInterface 'sys' (system) maps logical port 'IRQ', which abstraction definition {ABS_A} makes illegal in onSystem group 'clock'"),
    ]


def test_scr_6_26_reports_the_ports_of_a_component_without_views_that_are_not_phantom():
    phantom_interface = _structured_port("intf", struct_type="interface", packed=False)
    phantom_interface.structured.phantom = True
    phantom_struct = _structured_port("st")
    phantom_struct.structured.direction = D.PHANTOM
    ports = [
        _directed_port("i", D.IN),
        _directed_port("ph", D.PHANTOM),
        ipxact.Port(name="t", transactional=ipxact.TransactionalPort(initiative=I.PHANTOM)),
        ipxact.Port(name="tr", transactional=ipxact.TransactionalPort(initiative=I.REQUIRES)),
        phantom_interface,
        phantom_struct,
        _structured_port("live", struct_type="interface", packed=False),
    ]
    viewless = _ported_component("viewless", *ports)
    with_views = _ported_component("with_views", *ports, design=TOP_DESIGN)
    no_model = ipxact.Component(vlnv=ipxact.VLNV("example.org", "ip", "no_model", "1.0"))

    assert _single_doc(viewless, "SCR 6.26") == [
        (
            "component has no views, but its ports 'i', 'tr', 'live' are not phantom: a component without views "
            "shall contain only phantom ports",
            "example.org:ip:viewless:1.0",
        )
    ]
    assert _single_doc(with_views, "SCR 6.26") == _single_doc(no_model, "SCR 6.26") == []


def _directed_struct(name, direction, *sub_ports, struct_type="struct"):
    structured = _structured(struct_type=struct_type, packed=struct_type != "interface", sub_ports=sub_ports)
    structured.direction = direction
    return ipxact.SubPort(name=name, structured=structured)


def _wire_sub_port(name, direction):
    return ipxact.SubPort(name=name, wire=ipxact.WirePort(direction=direction))


def test_scr_6_28_reports_a_struct_whose_directions_differ():
    same = _directed_struct("same", D.OUT, _wire_sub_port("a", D.OUT), _directed_struct("in", D.OUT, _wire_sub_port("b", D.OUT)))
    mixed = _directed_struct("mixed", D.IN, _wire_sub_port("a", D.IN), _directed_struct("inner", D.IN, _wire_sub_port("b", D.OUT)))
    no_direction = _directed_struct("nodir", None, _wire_sub_port("a", D.IN), _wire_sub_port("b", D.IN))
    modport = _directed_struct(
        "bus_if",
        None,
        _wire_sub_port("req", D.OUT),  # an interface's subPorts are not compared with each other
        _wire_sub_port("gnt", D.IN),
        _directed_struct("pkt", D.OUT, _wire_sub_port("x", D.OUT), _wire_sub_port("y", D.IN)),  # checked on its own
        struct_type="interface",
    )
    union = _directed_struct("u", D.IN, _wire_sub_port("a", D.OUT), struct_type="union")
    a = _ported_component(
        "a",
        *(ipxact.Port(name=s.name, structured=s.structured) for s in (same, mixed, no_direction, modport, union)),
    )

    assert _single_doc(a, "SCR 6.28") == [
        (
            "structured port 'mixed' is a struct whose directions differ: in for 'mixed', 'mixed.a', 'mixed.inner'; "
            "out for 'mixed.inner.b'. All shall be equal",
            "example.org:ip:a:1.0/mixed",
        ),
        (
            "structured port 'bus_if.pkt' is a struct whose directions differ: out for 'bus_if.pkt', "
            "'bus_if.pkt.x'; in for 'bus_if.pkt.y'. All shall be equal",
            "example.org:ip:a:1.0/bus_if.pkt",
        ),
        (
            "structured port 'u' is a union whose directions differ: in for 'u'; out for 'u.a'. All shall be equal",
            "example.org:ip:a:1.0/u",
        ),
    ]


def _path_ref(reference, *steps):
    """Gives reference the subPortReferences steps, each a name or (name, (left, right)) with a partSelect."""
    reference.sub_port_refs = [
        ipxact.SubPortReference(
            sub_port_ref=step[0], part_select=ipxact.PartSelect(range=_bound(ipxact.Range, *step[1]))
        )
        if isinstance(step, tuple)
        else ipxact.SubPortReference(sub_port_ref=step)
        for step in steps
    ]
    return reference


def test_scr_6_56_reports_a_part_select_that_is_not_at_the_end_of_the_path():
    own = ipxact.PartSelect(range=_bound(ipxact.Range, 3, 0))
    end = _path_ref(ipxact.PortMap(logical_port="A", physical_port="req"), "hdr", ("addr", (3, 0)))
    own_only = _path_ref(ipxact.PortMap(logical_port="B", physical_port="req", part_select=own), "hdr", "addr")
    middle = _path_ref(ipxact.PortMap(logical_port="C", physical_port="req"), ("hdr", (1, 0)), "addr")
    both = _path_ref(ipxact.PortMap(logical_port="D", physical_port="req", part_select=own), "hdr", ("addr", (3, 0)))
    no_path = ipxact.PortMap(logical_port="E", physical_port="vec", part_select=own)  # ends at the port itself
    bif = _mapped_bus_interface("bif", M.INITIATOR)
    bif.abstraction_types[0].port_maps = [end, own_only, middle, both, no_path]
    a = _ported_component("a", bus_interfaces=[bif])
    internal = _path_ref(_port_ref("u0", "req"), ("hdr", (1, 0)), "addr")
    external = _path_ref(ipxact.ExternalPortReference(port_ref="top_req", part_select=own), "hdr", ("addr", (3, 0)))
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance("u0", a.vlnv)],
        ad_hoc_connections=[_ad_hoc("c0", internal, external)],
    )

    linked = link(design, _make_library(a))

    leaf = "a partSelect shall apply only to the (sub)port the path ends at"
    assert [(d.message, d.location) for d in linked.diagnostics if d.rule_id == "SCR 6.56"] == [
        (
            f"busInterface 'bif' (initiator) maps logical port 'C' to port 'req.hdr.addr' with a partSelect on "
            f"'req.hdr', which is not the end of the path: {leaf}",
            "example.org:ip:a:1.0/bif",
        ),
        (
            f"busInterface 'bif' (initiator) maps logical port 'D' to port 'req.hdr.addr' with a partSelect both on the "
            f"reference and on its last subPortReference 'addr': {leaf}, once",
            "example.org:ip:a:1.0/bif",
        ),
        (
            f"adHocConnection 'c0' references u0/req.hdr.addr with a partSelect on 'req.hdr', which is not the "
            f"end of the path: {leaf}",
            f"{TOP_DESIGN}/c0",
        ),
        (
            f"adHocConnection 'c0' references external port top_req.hdr.addr with a partSelect both on the "
            f"reference and on its last subPortReference 'addr': {leaf}, once",
            f"{TOP_DESIGN}/c0",
        ),
    ]


def _monitor_of(name, watched_mode, group=None):
    bus_interface = _bus_interface(name, BUS_A, M.MONITOR)
    bus_interface.monitor = ipxact.MonitorInterface(interface_mode=watched_mode, group=group)
    return bus_interface


def _system_of(name, mode, group):
    bus_interface = _bus_interface(name, BUS_A, mode)
    system = ipxact.SystemInterface(group=group)
    if mode == M.SYSTEM:
        bus_interface.system = system
    else:
        bus_interface.mirrored_system = system
    return bus_interface


def _monitor_interconnection(name, active, *monitors):
    """active and each monitor are (instance name, bus interface name)."""
    return ipxact.MonitorInterconnection(
        name=name,
        monitored_active_interface=ipxact.MonitorInterfaceRef(*active),
        monitor_interfaces=[ipxact.MonitorInterfaceRef(*monitor) for monitor in monitors],
    )


def _link_monitored(components, interconnections=(), monitor_interconnections=()):
    """Links a design instantiating each component once, named after it."""
    design = ipxact.Design(
        vlnv=TOP_DESIGN,
        component_instances=[_instance(c.vlnv.name, c.vlnv) for c in components],
        interconnections=list(interconnections),
        monitor_interconnections=list(monitor_interconnections),
    )
    return link(design, _make_library(_bus_definition(BUS_A), *components))


def test_scr_2_1_reports_monitor_interfaces_that_do_not_resolve():
    cpu = _component(ipxact.VLNV("example.org", "ip", "cpu", "1.0"), _bus_interface("bif", BUS_A, M.INITIATOR))
    probe = _component(ipxact.VLNV("example.org", "ip", "probe", "1.0"), _monitor_of("mon", M.INITIATOR))
    linked = _link_monitored(
        [cpu, probe],
        monitor_interconnections=[
            _monitor_interconnection("m0", ("ghost", "bif"), ("probe", "mon")),
            _monitor_interconnection("m1", ("cpu", "bif"), ("probe", "nope")),
        ],
    )

    assert _rule(linked.diagnostics, "SCR 2.1") == [
        (
            "monitorInterconnection 'm0' monitoredActiveInterface componentInstanceRef 'ghost' does not "
            "resolve to a component instance",
            "example.org:soc:top_design:1.0/m0",
        ),
        (
            "monitorInterconnection 'm1' monitorInterface busRef 'nope' does not match a busInterface on "
            "component instance 'probe'",
            "example.org:soc:top_design:1.0/m1",
        ),
    ]
    # m0 is left out, as its monitoredActiveInterface does not resolve; m1 is kept without the
    # monitorInterface that does not.
    assert [(m.name, m.monitor_interfaces) for m in linked.monitor_interconnections] == [("m1", [])]


def test_scr_4_1_and_4_2_still_check_a_monitor_interconnection_with_a_reference_that_does_not_resolve():
    cpu = _component(ipxact.VLNV("example.org", "ip", "cpu", "1.0"), _bus_interface("bif", BUS_A, M.INITIATOR))
    probe = _component(ipxact.VLNV("example.org", "ip", "probe", "1.0"), _monitor_of("mon", M.INITIATOR))
    linked = _link_monitored(
        [cpu, probe],
        monitor_interconnections=[
            _monitor_interconnection("m0", ("probe", "mon"), ("probe", "typo")),
            _monitor_interconnection("m1", ("probe", "mon"), ("cpu", "bif"), ("cpu", "typo")),
        ],
    )

    assert [(d.rule_id, d.location) for d in linked.diagnostics if d.rule_id] == [
        ("SCR 2.1", "example.org:soc:top_design:1.0/m0"),
        ("SCR 2.1", "example.org:soc:top_design:1.0/m1"),
        ("SCR 4.1", "example.org:soc:top_design:1.0/m0"),
        ("SCR 4.1", "example.org:soc:top_design:1.0/m1"),
        ("SCR 4.2", "example.org:soc:top_design:1.0/m1"),
        ("SCR 4.5", "example.org:soc:top_design:1.0/probe/mon"),
    ]


def test_scr_4_1_reports_an_active_or_monitored_active_interface_that_is_a_monitor():
    cpu = _component(ipxact.VLNV("example.org", "ip", "cpu", "1.0"), _monitor_of("mon", M.INITIATOR))
    ram = _component(ipxact.VLNV("example.org", "ip", "ram", "1.0"), _bus_interface("bif", BUS_A, M.TARGET))
    probe = _component(ipxact.VLNV("example.org", "ip", "probe", "1.0"), _monitor_of("mon", M.INITIATOR))
    linked = _link_monitored(
        [cpu, ram, probe],
        interconnections=[_interconnection("conn0", _active_interface("cpu", "mon"), _active_interface("ram", "bif"))],
        monitor_interconnections=[_monitor_interconnection("m0", ("probe", "mon"), ("cpu", "mon"))],
    )

    assert [message for message, _ in _rule(linked.diagnostics, "SCR 4.1")] == [
        "interconnection 'conn0' activeInterface cpu/mon references a monitor interface, but it shall "
        "reference an initiator, target, system, mirroredInitiator, mirroredTarget or mirroredSystem interface",
        "monitorInterconnection 'm0' monitoredActiveInterface probe/mon references a monitor interface, but "
        "it shall reference an initiator, target, system, mirroredInitiator, mirroredTarget or mirroredSystem "
        "interface",
    ]


def test_scr_4_2_to_4_4_check_the_monitor_interfaces_against_the_monitored_one():
    cpu = _component(ipxact.VLNV("example.org", "ip", "cpu", "1.0"), _bus_interface("bif", BUS_A, M.INITIATOR))
    clocks = _component(ipxact.VLNV("example.org", "ip", "clocks", "1.0"), _system_of("clk", M.SYSTEM, "clock"))
    probe = _component(
        ipxact.VLNV("example.org", "ip", "probe", "1.0"),
        _monitor_of("watch_init", M.INITIATOR),
        _monitor_of("watch_target", M.TARGET),
        _bus_interface("init", BUS_A, M.INITIATOR),
        _monitor_of("watch_clk", M.SYSTEM, "clock"),
        _monitor_of("watch_rst", M.SYSTEM, "reset"),
        _monitor_of("watch_any", M.SYSTEM),
    )
    linked = _link_monitored(
        [cpu, clocks, probe],
        monitor_interconnections=[
            _monitor_interconnection(
                "m0", ("cpu", "bif"), ("probe", "watch_init"), ("probe", "watch_target"), ("probe", "init")
            ),
            _monitor_interconnection(
                "m1", ("clocks", "clk"), ("probe", "watch_clk"), ("probe", "watch_rst"), ("probe", "watch_any")
            ),
        ],
    )

    assert _rules(linked, "SCR 4.2", "SCR 4.3", "SCR 4.4") == [
        ("SCR 4.2", "monitorInterconnection 'm0' monitorInterface probe/init is an initiator interface, not a monitor interface"),
        (
            "SCR 4.3",
            "monitorInterconnection 'm0' monitorInterface probe/watch_target has interfaceMode target, but "
            "monitoredActiveInterface cpu/bif is an initiator interface",
        ),
        (
            "SCR 4.4",
            "monitorInterconnection 'm1' connects monitor interface probe/watch_rst to system interface "
            "clocks/clk (group 'clock'), but the monitor interface has group 'reset'",
        ),
        (
            "SCR 4.4",
            "monitorInterconnection 'm1' connects monitor interface probe/watch_any to system interface "
            "clocks/clk (group 'clock'), but the monitor interface has no group",
        ),
    ]


def test_scr_4_5_reports_an_interface_in_two_monitor_interconnections():
    cpu = _component(ipxact.VLNV("example.org", "ip", "cpu", "1.0"), _bus_interface("bif", BUS_A, M.INITIATOR))
    probe = _component(
        ipxact.VLNV("example.org", "ip", "probe", "1.0"), _monitor_of("a", M.INITIATOR), _monitor_of("b", M.INITIATOR)
    )
    linked = _link_monitored(
        [cpu, probe],
        monitor_interconnections=[
            _monitor_interconnection("m0", ("cpu", "bif"), ("probe", "a"), ("probe", "b")),
            _monitor_interconnection("m1", ("cpu", "bif"), ("probe", "b")),
        ],
    )

    assert _rule(linked.diagnostics, "SCR 4.5") == [
        (
            "component instance 'cpu' bus interface 'bif' appears in more than one monitorInterconnection: m0, m1",
            "example.org:soc:top_design:1.0/cpu/bif",
        ),
        (
            "component instance 'probe' bus interface 'b' appears in more than one monitorInterconnection: m0, m1",
            "example.org:soc:top_design:1.0/probe/b",
        ),
    ]


def test_scr_4_5_counts_monitor_interconnections_not_their_names():
    cpu = _component(ipxact.VLNV("example.org", "ip", "cpu", "1.0"), _bus_interface("bif", BUS_A, M.INITIATOR))
    probe = _component(
        ipxact.VLNV("example.org", "ip", "probe", "1.0"), _monitor_of("a", M.INITIATOR), _monitor_of("b", M.INITIATOR)
    )
    linked = _link_monitored(
        [cpu, probe],
        monitor_interconnections=[
            _monitor_interconnection("m0", ("cpu", "bif"), ("probe", "a"), ("probe", "a")),
            _monitor_interconnection("m0", ("cpu", "bif"), ("probe", "b")),
        ],
    )

    # cpu/bif is in two elements that share a name; probe/a is twice in one element, which is
    # still one monitorInterconnection.
    assert _rule(linked.diagnostics, "SCR 4.5") == [
        (
            "component instance 'cpu' bus interface 'bif' appears in more than one monitorInterconnection: m0, m0",
            "example.org:soc:top_design:1.0/cpu/bif",
        ),
    ]


def test_scr_4_6_reports_a_monitor_port_that_is_not_an_input_or_provides():
    monitor = _mapped_bus_interface(
        "mon", M.MONITOR, ("A", "din"), ("B", "dout"), ("C", "dout"), ("D", "req"), ("E", "prov"), ("F", "missing")
    )
    monitor.monitor = ipxact.MonitorInterface(interface_mode=M.INITIATOR)
    initiator = _mapped_bus_interface("bif", M.INITIATOR, ("B", "dout"))
    component = _ported_component(
        "probe",
        _directed_port("din", D.IN),
        _directed_port("dout", D.OUT),
        _trans_port("req", I.REQUIRES),
        _trans_port("prov", I.PROVIDES),
        bus_interfaces=[monitor, initiator],
    )

    assert _single_doc(component, "SCR 4.6") == [
        (
            "monitor bus interface 'mon' maps port 'dout', which has direction out, but a port mapped in a "
            "monitor interface shall have direction in",
            "example.org:ip:probe:1.0/mon",
        ),
        (
            "monitor bus interface 'mon' maps port 'req', which has initiative requires, but a port mapped "
            "in a monitor interface shall have initiative provides",
            "example.org:ip:probe:1.0/mon",
        ),
    ]


def test_scr_5_2_reports_a_user_or_generated_parameter_without_a_parameter_id():
    component = _parameterized_component()
    component.parameters += [
        ipxact.Parameter(name="NO_ID", value=ipxact.Expression("1"), resolve="user"),
        ipxact.Parameter(name="GEN", value=ipxact.Expression("1"), resolve="generated", parameter_id="GEN_ID"),
        ipxact.Parameter(name="IMM", value=ipxact.Expression("1")),
    ]
    component.model.component_instantiations[0].module_parameters.append(
        ipxact.ModuleParameter(name="MP", value=ipxact.Expression("1"), resolve="generated")
    )

    assert _rule(SCR.run_single_doc_checks(component), "SCR 5.2") == [
        ('parameter \'MP\' has resolve="generated" but no parameterId', "example.org:ip:leaf:1.0/MP"),
        ('parameter \'NO_ID\' has resolve="user" but no parameterId', "example.org:ip:leaf:1.0/NO_ID"),
    ]


def test_scr_5_14_reports_references_to_a_component_instantiation_parameter_from_outside_it():
    component = _parameterized_component()  # componentInstantiation 'rtl' holds P_ID
    component.parameters.append(ipxact.Parameter(name="OUT", value=ipxact.Expression('P_ID + 1 + $bits("P_ID")')))
    component.model.component_instantiations[0].module_parameters.append(
        ipxact.ModuleParameter(name="IN", value=ipxact.Expression("P_ID * 2"))  # inside 'rtl': allowed
    )
    component.model.component_instantiations.append(
        ipxact.ComponentInstantiation(
            name="other", module_parameters=[ipxact.ModuleParameter(name="Q", value=ipxact.Expression("P_ID"))]
        )
    )

    assert _rule(SCR.run_single_doc_checks(component), "SCR 5.14") == [
        (
            "expression 'P_ID' in componentInstantiation 'other' refers to parameter 'P_ID' of "
            "componentInstantiation 'rtl'",
            "example.org:ip:leaf:1.0/rtl",
        ),
        (
            "expression 'P_ID + 1 + $bits(\"P_ID\")' in the component refers to parameter 'P_ID' of "
            "componentInstantiation 'rtl'",
            "example.org:ip:leaf:1.0/rtl",
        ),
    ]


def test_scr_5_14_accepts_a_parameter_id_that_two_component_instantiations_each_have():
    def instantiation(name):
        return ipxact.ComponentInstantiation(
            name=name,
            module_parameters=[
                ipxact.ModuleParameter(name="W", value=ipxact.Expression("8"), parameter_id="W_ID"),
                ipxact.ModuleParameter(name="X", value=ipxact.Expression("W_ID + 1")),
            ],
        )

    component = _parameterized_component()
    component.model.component_instantiations = [instantiation("vlog"), instantiation("vhdl")]
    component.parameters.append(ipxact.Parameter(name="OUT", value=ipxact.Expression("W_ID")))

    assert _rule(SCR.run_single_doc_checks(component), "SCR 5.14") == [
        (
            "expression 'W_ID' in the component refers to parameter 'W_ID' of componentInstantiations "
            "'vlog' and 'vhdl'",
            "example.org:ip:leaf:1.0/vlog",
        )
    ]


def test_scr_5_28_reports_a_configurable_element_value_for_an_immediate_parameter():
    component = _parameterized_component()
    component.parameters[0].resolve = "user"  # WIDTH; BIF_W keeps the default, immediate

    assert _rule(_configured(component, WIDTH_ID="16", BIF_W_ID="4").diagnostics, "SCR 5.28") == [
        (
            "configurableElementValue 'BIF_W_ID' of component instance 'u0' references parameter 'BIF_W' of "
            "component example.org:ip:leaf:1.0, whose resolve is immediate",
            "example.org:soc:top:1.0/u0",
        )
    ]




def test_scr_5_18_reports_a_name_that_is_no_parameter_id_of_the_document():
    component = _parameterized_component()
    component.parameters += [
        ipxact.Parameter(name="OK", value=ipxact.Expression("$clog2(WIDTH_ID) + 'h10"), parameter_id="OK_ID"),
        ipxact.Parameter(name="ARR", value=ipxact.Expression("'{default: WIDTH_ID}"), parameter_id="ARR_ID"),
        ipxact.Parameter(name="STR", value=ipxact.Expression('"GHOST"'), parameter_id="STR_ID"),
        ipxact.Parameter(name="BAD", value=ipxact.Expression("'{1, GHOST}"), parameter_id="BAD_ID"),
        ipxact.Parameter(name="PKG", value=ipxact.Expression("pkg::WIDTH"), parameter_id="PKG_ID"),
    ]

    assert [message for message, _ in _rule(SCR.run_single_doc_checks(component), "SCR 5.18")] == [
        "expression ''{1, GHOST}' in Parameter 'BAD' refers to 'GHOST', which is not the parameterId of a "
        "parameter in the document",
        "expression 'pkg::WIDTH' in Parameter 'PKG' refers to 'pkg::WIDTH', which is not the parameterId of a "
        "parameter in the document",
    ]


def test_scr_5_18_leaves_pattern_keys_and_cast_keywords():
    component = _parameterized_component()
    component.parameters += [
        ipxact.Parameter(
            name="CFG", value=ipxact.Expression("'{AddrWidth: 32, DataWidth: WIDTH_ID}"), parameter_id="CFG_ID"
        ),
        ipxact.Parameter(
            name="NEST", value=ipxact.Expression("'{Bus: '{Width: 8}, Len: GHOST}"), parameter_id="NEST_ID"
        ),
        ipxact.Parameter(
            name="TERN", value=ipxact.Expression("'{WIDTH_ID > 8 ? 1 : MISSING, 0}"), parameter_id="TERN_ID"
        ),
        ipxact.Parameter(
            name="CAST",
            value=ipxact.Expression("logic'(WIDTH_ID) + integer'(1) + $bits(string'(\"a\")) + $bits(type(WIDTH_ID))"),
            parameter_id="CAST_ID",
        ),
    ]

    # a key is a member name, but a value, or a name after ?, is a reference
    assert [message for message, _ in _rule(SCR.run_single_doc_checks(component), "SCR 5.18")] == [
        "expression ''{Bus: '{Width: 8}, Len: GHOST}' in Parameter 'NEST' refers to 'GHOST', which is not the "
        "parameterId of a parameter in the document",
        "expression ''{WIDTH_ID > 8 ? 1 : MISSING, 0}' in Parameter 'TERN' refers to 'MISSING', which is not the "
        "parameterId of a parameter in the document",
    ]


def test_scr_5_19_reports_each_group_of_circular_parameter_references_once():
    component = _parameterized_component()
    component.parameters += [
        ipxact.Parameter(name="A", value=ipxact.Expression("B_ID + 1"), parameter_id="A_ID"),
        ipxact.Parameter(name="B", value=ipxact.Expression("C_ID"), parameter_id="B_ID"),
        ipxact.Parameter(name="C", value=ipxact.Expression("A_ID * WIDTH_ID"), parameter_id="C_ID"),
        ipxact.Parameter(name="SELF", value=ipxact.Expression("SELF_ID"), parameter_id="SELF_ID"),
        # met first from a parameterId that is not their smallest
        ipxact.Parameter(name="Y", value=ipxact.Expression("X_ID"), parameter_id="Y_ID"),
        ipxact.Parameter(name="X", value=ipxact.Expression("Y_ID"), parameter_id="X_ID"),
        ipxact.Parameter(name="Z3", value=ipxact.Expression("Z1_ID"), parameter_id="Z3_ID"),
        ipxact.Parameter(name="Z1", value=ipxact.Expression("Z2_ID"), parameter_id="Z1_ID"),
        ipxact.Parameter(name="Z2", value=ipxact.Expression("Z3_ID"), parameter_id="Z2_ID"),
        # two loops through N_ID: one group, reported once
        ipxact.Parameter(name="N", value=ipxact.Expression("M_ID + O_ID"), parameter_id="N_ID"),
        ipxact.Parameter(name="M", value=ipxact.Expression("N_ID"), parameter_id="M_ID"),
        ipxact.Parameter(name="O", value=ipxact.Expression("N_ID"), parameter_id="O_ID"),
    ]

    assert _rule(SCR.run_single_doc_checks(component), "SCR 5.19") == [
        ("parameter references are circular: A_ID -> B_ID -> C_ID -> A_ID", "example.org:ip:leaf:1.0/A"),
        ("parameter references are circular: M_ID -> N_ID -> M_ID", "example.org:ip:leaf:1.0/M"),
        ("parameter references are circular: SELF_ID -> SELF_ID", "example.org:ip:leaf:1.0/SELF"),
        ("parameter references are circular: X_ID -> Y_ID -> X_ID", "example.org:ip:leaf:1.0/X"),
        ("parameter references are circular: Z1_ID -> Z2_ID -> Z3_ID -> Z1_ID", "example.org:ip:leaf:1.0/Z1"),
    ]


def test_scr_5_21_reports_an_array_default_of_the_wrong_size():
    def array(name, value, *bounds):
        return ipxact.Parameter(
            name=name,
            value=ipxact.Expression(value),
            parameter_id=f"{name}_ID",
            arrays=[ipxact.ArrayBound(left=ipxact.Expression(l), right=ipxact.Expression(r)) for l, r in bounds],
        )

    component = _parameterized_component()
    component.parameters += [
        array("GOOD", "'{'{1, 2}, '{3, 4}, '{5, 6}}", ("0", "2"), ("1", "0")),
        array("SHORT", "'{1, 2}", ("WIDTH_ID-6", "0")),  # [2:0]: 3 items
        array("RAGGED", "'{'{1, 2}, '{3}}", ("0", "1"), ("0", "1")),
        array("FILLED", "'{default: 0}", ("0", "7")),
        array("COPY", "GOOD_ID", ("0", "2"), ("1", "0")),
    ]

    assert _rule(SCR.run_single_doc_checks(component), "SCR 5.21") == [
        (
            "parameter 'SHORT' has the value \"'{1, 2}\", whose dimension 1 has 2 items, but its arrays "
            "element gives that dimension 3",
            "example.org:ip:leaf:1.0/SHORT",
        ),
        (
            "parameter 'RAGGED' has the value \"'{'{1, 2}, '{3}}\", whose dimension 2 has 1 items, but its "
            "arrays element gives that dimension 2",
            "example.org:ip:leaf:1.0/RAGGED",
        ),
    ]


def test_scr_5_17_reports_an_expression_that_is_not_systemverilog_and_5_18_leaves_it():
    component = _parameterized_component()
    component.parameters += [
        ipxact.Parameter(name="HEX", value=ipxact.Expression("0x100"), parameter_id="HEX_ID"),
        ipxact.Parameter(name="OPEN", value=ipxact.Expression("WIDTH_ID ?"), parameter_id="OPEN_ID"),
        ipxact.Parameter(name="TWO", value=ipxact.Expression("1;"), parameter_id="TWO_ID"),
        ipxact.Parameter(name="OK", value=ipxact.Expression("'{1, $clog2(WIDTH_ID)}"), parameter_id="OK_ID"),
    ]
    diagnostics = SCR.run_single_doc_checks(component)

    assert [message for message, _ in _rule(diagnostics, "SCR 5.17")] == [
        "expression '0x100' in Parameter 'HEX' is not SystemVerilog: it does not parse as one expression",
        "expression 'WIDTH_ID ?' in Parameter 'OPEN' is not SystemVerilog: expected expression",
        "expression '1;' in Parameter 'TWO' is not SystemVerilog: it does not parse as one expression",
    ]
    assert _rule(diagnostics, "SCR 5.18") == []


def test_scr_5_17_accepts_a_data_type_where_a_type_parameter_value_can_be():
    component = _parameterized_component()
    component.parameters += [
        ipxact.Parameter(name="T", value=ipxact.Expression("logic [WIDTH_ID-1:0]"), parameter_id="T_ID", resolve="user"),
        ipxact.Parameter(name="U", value=ipxact.Expression("logic [3:0]"), parameter_id="U_ID", resolve="user"),
        ipxact.Parameter(name="S", value=ipxact.Expression("my_struct_t"), parameter_id="S_ID", resolve="user"),
    ]
    component.model.component_instantiations[0].module_parameters += [
        ipxact.ModuleParameter(name="T", value=ipxact.Expression("T_ID"), data_type="type"),
        ipxact.ModuleParameter(name="S", value=ipxact.Expression("S_ID"), data_type="type"),
    ]
    diagnostics = SCR.run_single_doc_checks(component)

    # U is not a type parameter: no moduleParameter with dataType="type" names it
    assert [message for message, _ in _rule(diagnostics, "SCR 5.17")] == [
        "expression 'logic [3:0]' in Parameter 'U' is not SystemVerilog: it does not parse as one expression"
    ]
    assert _rule(diagnostics, "SCR 5.18") == []  # my_struct_t is a type name, not a reference

    def configured(name, value):
        v = component.vlnv
        reference = ipxact.VLNVRef(v.vendor, v.library, v.name, v.version, {"T_ID": ipxact.Expression(value)})
        return ipxact.ComponentInstance(instance_name=name, component_ref=reference)

    design = _design(TOP_DESIGN, [configured("u0", "logic [15:0]"), configured("u1", "logic [")], [])
    assert [message for message, _ in _rule(SCR.run_single_doc_checks(design), "SCR 5.17")] == [
        "expression 'logic [' in VLNVRef 'leaf' is not a SystemVerilog expression or data type: it does not "
        "parse as one expression"
    ]
