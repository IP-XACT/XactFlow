"""IEEE 1685-2022 Annex B, Table B.1: Cross-references and VLNVs (43 rules, SCR 1.1-1.43).

SCR 1.2, SCR 1.5, SCR 1.9 and SCR 1.42 are implemented, exercised by link.resolver. Every other
rule in this table is registered via stub() so it is tracked and discoverable through
SCR.all_rules(), with no check logic yet.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, Iterator, List, Set, Tuple

import ipxact

from ..diagnostics import Diagnostic, Severity
from .registry import rule, stub

if TYPE_CHECKING:
    from ..library import Library
    from ..link.model import LinkedDesign


stub(
    id="SCR 1.1",
    table="B.1",
    name="uniqueVLNV",
    single_doc_check=False,
    post_config=False,
    description=(
        "Every IP-XACT document visible to a tool shall have a unique VLNV. Applies only to "
        "documents visible to a particular tool or DE at one time. In particular, users are "
        "likely to store multiple versions of the same documents, with the same VLNVs, in "
        "source control systems."
    ),
)


@rule(
    id="SCR 1.9",
    table="B.1",
    name="compRefVLNVisComp",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in a componentInstanceRef element in a design shall be a reference to a "
        "component."
    ),
)
def _check_component_ref_is_component(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    for instance_ref in linked.design.component_instances:
        vlnv = instance_ref.component_ref.vlnv
        if linked.library.get_component(vlnv) is not None:
            continue
        existing = linked.library.get(vlnv)
        if existing is None:
            detail = f"no document with VLNV {vlnv} was found in the library"
        else:
            detail = f"VLNV {vlnv} resolves to a {type(existing).__name__}, not a component"
        yield Diagnostic(
            message=(
                f"componentInstance '{instance_ref.instance_name}' componentRef does not "
                f"resolve to a component: {detail}"
            ),
            severity=Severity.ERROR,
            location=f"{linked.vlnv}/{instance_ref.instance_name}",
            rule_id="SCR 1.9",
            rule_name="compRefVLNVisComp",
        )


@rule(
    id="SCR 1.2",
    table="B.1",
    name="anyVLNVRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "Any VLNV in an IP-XACT document used to reference another IP-XACT document shall "
        "precisely match the identifying VLNV of an existing IP-XACT document. In the schema, "
        "such references always use the attribute group versionedIdentifier."
    ),
)
def _check_bus_interface_vlnv_refs_exist(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked for the bus interfaces of the instances' components and of the component containing
    the design (LinkedDesign.component), whose bus interfaces the hierInterfaces connect."""
    # once per component, not per instance: the reference is in the component's file.
    components = {instance.component_vlnv: instance.component for instance in linked.instances.values()}
    if linked.component is not None:
        components.setdefault(linked.component.vlnv, linked.component)
    for component_vlnv, component in components.items():
        for bus_interface in component.bus_interfaces:
            bus_vlnv = bus_interface.bus_type.vlnv
            if linked.library.get_bus_definition(bus_vlnv) is None:
                yield Diagnostic(
                    message=(
                        f"busInterface '{bus_interface.name}' busType references VLNV "
                        f"{bus_vlnv}, which does not resolve to a busDefinition in the library"
                    ),
                    severity=Severity.ERROR,
                    location=f"{component_vlnv}/{bus_interface.name}",
                    rule_id="SCR 1.2",
                    rule_name="anyVLNVRefMustExist",
                )
            for abstraction_type in bus_interface.abstraction_types:
                abstraction_vlnv = abstraction_type.abstraction_ref.vlnv
                if linked.library.get_abstraction_definition(abstraction_vlnv) is None:
                    yield Diagnostic(
                        message=(
                            f"busInterface '{bus_interface.name}' abstractionRef references "
                            f"VLNV {abstraction_vlnv}, which does not resolve to an "
                            f"abstractionDefinition in the library"
                        ),
                        severity=Severity.ERROR,
                        location=f"{component_vlnv}/{bus_interface.name}",
                        rule_id="SCR 1.2",
                        rule_name="anyVLNVRefMustExist",
                    )


stub(
    id="SCR 1.3",
    table="B.1",
    name="busDefExtendsVLNVIsBusDef",
    single_doc_check=False,
    post_config=False,
    description="The VLNV in an extends element in a bus definition shall be a reference to a bus definition.",
)

stub(
    id="SCR 1.4",
    table="B.1",
    name="busTypeVLNVIsBusDef",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in a busType element in a bus interface or abstraction definition shall be a "
        "reference to a bus definition."
    ),
)

@rule(
    id="SCR 1.5",
    table="B.1",
    name="designRefVLNVIsDesign",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in a designRef element in a design configuration or designInstantiation "
        "element in a component shall be a reference to a design."
    ),
)
def _check_design_ref_is_design(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Checked for the linked design configuration and the designInstantiations of the component
    containing the design (LinkedDesign.component) and of the instances' components, once per
    component: the designs of the hierarchy one level down."""
    references = []
    configuration = linked.design_configuration
    if configuration is not None and configuration.design_ref is not None:
        references.append(
            (f"designConfiguration {configuration.vlnv}", str(configuration.vlnv), configuration.design_ref.vlnv)
        )
    components = [linked.component] if linked.component is not None else []
    components += {instance.component_vlnv: instance.component for instance in linked.instances.values()}.values()
    seen = set()
    for component in components:
        if component.vlnv in seen or component.model is None:
            continue
        seen.add(component.vlnv)
        for instantiation in component.model.design_instantiations:
            references.append(
                (
                    f"component {component.vlnv} designInstantiation '{instantiation.name}'",
                    f"{component.vlnv}/{instantiation.name}",
                    instantiation.design_ref.vlnv,
                )
            )
    for where, location, vlnv in references:
        # the linked design need not be in the library, e.g. the design file given to the CLI.
        if vlnv == linked.vlnv or linked.library.get_design(vlnv) is not None:
            continue
        existing = linked.library.get(vlnv)
        if existing is None:
            detail = f"no document with VLNV {vlnv} was found in the library"
        else:
            detail = f"VLNV {vlnv} resolves to a {type(existing).__name__}, not a design"
        yield Diagnostic(
            message=f"{where} designRef does not resolve to a design: {detail}",
            severity=Severity.ERROR,
            location=location,
            rule_id="SCR 1.5",
            rule_name="designRefVLNVIsDesign",
        )

stub(
    id="SCR 1.6",
    table="B.1",
    name="designCfgRefVLNVisDesignCfg",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in a designConfigurationRef element in a designConfigurationInstantiation "
        "element in a component shall be a reference to a designConfiguration."
    ),
)

stub(
    id="SCR 1.7",
    table="B.1",
    name="cfgChainRefVLNVIsGenChain",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in a generatorChainRef element in a design configuration shall be a "
        "reference to a generator chain."
    ),
)

stub(
    id="SCR 1.8",
    table="B.1",
    name="selChainRefVLNVIsGenChain",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in a generatorChainRef subelement of the element generatorChainSelector in a "
        "generator chain shall be a reference to a generator chain."
    ),
)

stub(
    id="SCR 1.10",
    table="B.1",
    name="legalTopDocTypes",
    single_doc_check=True,
    post_config=False,
    description=(
        "The XML document element of an IP-XACT document shall be an abstractor, "
        "abstractionDefinition, busDefinition, component, design, designConfiguration, "
        "generatorChain, typeDefinitions, or catalog element."
    ),
)

stub(
    id="SCR 1.11",
    table="B.1",
    name="absTypeVLNVIsAbsDef",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in an abstractionType element in a component or abstractor shall reference "
        "an abstractionDefiniton."
    ),
)

stub(
    id="SCR 1.12",
    table="B.1",
    name="busTypeMustMatch",
    single_doc_check=False,
    post_config=False,
    description=(
        "If a bus interface contains an abstractionType subelement, the abstraction "
        "definition’s busType element and the bus interface’s busType element shall reference "
        "the same bus definition. In other words, the abstraction referenced shall be an "
        "abstraction of the referenced bus."
    ),
)

stub(
    id="SCR 1.13",
    table="B.1",
    name="absRefVLNVIsAbstractor",
    single_doc_check=False,
    post_config=False,
    description="The VLNV in an abstractorRef in a designConfiguration shall reference an abstractor.",
)

stub(
    id="SCR 1.14",
    table="B.1",
    name="absDefExtendsVLNVIsAbsDef",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in an extends element in an abstraction definition shall be a reference to "
        "an abstraction definition."
    ),
)

stub(
    id="SCR 1.15",
    table="B.1",
    name="CatalogVLNVReference",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV within an ipxactFile/vlnv element in a catalog shall refer to an IP-XACT "
        "file whose file type matches the container of the ipxactFile/vlnv element. For "
        "example, all VLNVs within the catalog busDefinitions element shall refer to IP-XACT "
        "busDefinitions elements."
    ),
)

stub(
    id="SCR 1.16",
    table="B.1",
    name="viewDesignConfigurationInstantiationReference",
    single_doc_check=False,
    post_config=True,
    description=(
        "If a view contains a designConfigurationInstantiationRef and does not also contain a "
        "designInstantiationRef, then the referenced design configuration document shall "
        "contain a designRef element."
    ),
)

stub(
    id="SCR 1.17",
    table="B.1",
    name="DesignRefsMatch",
    single_doc_check=False,
    post_config=True,
    description=(
        "If a view contains a designConfigurationInstantiationRef and a "
        "designInstantiationRef and the design configuration contains a designRef, then the "
        "referenced design VLNVs shall match."
    ),
)

stub(
    id="SCR 1.18",
    table="B.1",
    name="typeDefinitionsRefVLNVisTypeDefinition",
    single_doc_check=False,
    post_config=False,
    description=(
        "The VLNV in a typeDefinitionsRef element in a component or typeDefinition shall be a "
        "reference to a typeDefinitions element."
    ),
)

stub(
    id="SCR 1.19",
    table="B.1",
    name="externalModeReference",
    single_doc_check=False,
    post_config=False,
    description=(
        "The modeRef attribute in an externalModeReference element shall reference a mode that "
        "exists in the typeDefinition referenced in the typeDefinitionsRef element."
    ),
)

stub(
    id="SCR 1.20",
    table="B.1",
    name="modeReference",
    single_doc_check=True,
    post_config=False,
    description=(
        "The modeRef attribute in a modeReference element shall reference a mode that exists "
        "in the encapsulating component or typeDefinitions."
    ),
)

stub(
    id="SCR 1.21",
    table="B.1",
    name="externalResetTypeReference",
    single_doc_check=False,
    post_config=False,
    description=(
        "The resetTypeRef attribute in an externalResetTypeReference element shall reference "
        "a resetType that exists in the typeDefinitions referenced in the typeDefinitionsRef "
        "element."
    ),
)

stub(
    id="SCR 1.22",
    table="B.1",
    name="resetTypeReference",
    single_doc_check=True,
    post_config=False,
    description=(
        "The resetTypeRef attribute in a resetTypeReference element shall reference a "
        "resetType that exists in the encapsulating component or typeDefinitions."
    ),
)

stub(
    id="SCR 1.23",
    table="B.1",
    name="externalViewReference",
    single_doc_check=False,
    post_config=False,
    description=(
        "The viewRef attribute in an externalViewReference element shall reference a view "
        "that exists in the typeDefinitions referenced in the typeDefinitionsRef element."
    ),
)

stub(
    id="SCR 1.24",
    table="B.1",
    name="viewReference",
    single_doc_check=True,
    post_config=False,
    description=(
        "The viewRef attribute in a viewReference element shall reference a view that exists "
        "in the encapsulating component or typeDefinitions."
    ),
)

stub(
    id="SCR 1.25",
    table="B.1",
    name="fieldAccessPolicyDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "A fieldAccessPolicyDefinitionRef shall reference a name of a "
        "fieldAccessPolicyDefinition in the referenced typeDefinitions."
    ),
)

stub(
    id="SCR 1.26",
    table="B.1",
    name="enumerationDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "An enumerationDefinitionRef shall reference a name of an enumerationDefinition in "
        "the referenced typeDefinitions."
    ),
)

stub(
    id="SCR 1.27",
    table="B.1",
    name="fieldDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "A fieldDefinitionRef shall reference a name of a fieldDefinition in the referenced "
        "typeDefinitions."
    ),
)

stub(
    id="SCR 1.28",
    table="B.1",
    name="registerDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "A registerDefinitionRef shall reference a name of a registerDefinition in the "
        "referenced typeDefinitions."
    ),
)

stub(
    id="SCR 1.29",
    table="B.1",
    name="registerFileDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "A registerFileDefinitionRef shall reference a name of a registerFileDefinition in "
        "the referenced typeDefinitions."
    ),
)

stub(
    id="SCR 1.30",
    table="B.1",
    name="addressBlockDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "An addressBlockDefinitionRef shall reference a name of an addressBlockDefinition in "
        "the referenced typeDefinitions."
    ),
)

stub(
    id="SCR 1.31",
    table="B.1",
    name="memoryMapDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "A memoryMapDefinitionRef shall reference a name of a memoryMapDefinition in the "
        "referenced typeDefinition."
    ),
)

stub(
    id="SCR 1.32",
    table="B.1",
    name="memoryRemapDefinitionNameRefMustExist",
    single_doc_check=False,
    post_config=False,
    description=(
        "A remapDefinitionRef shall reference a name of a memoryRemapDefinition in the "
        "referenced typeDefinition."
    ),
)

stub(
    id="SCR 1.33",
    table="B.1",
    name="modesMustBeLinked",
    single_doc_check=False,
    post_config=False,
    description=(
        "All modeRef element values in an element that is referenced in an fieldDefinitionRef, "
        "registerDefinitionRef, registerFileDefinitionRef, addressBlockDefinitionRef, "
        "bankDefinitionRef, memoryMapDefinitionRef, or memoryRemapDefinitionRef shall occur in "
        "externalModeReference element values of the corresponding externalTypeDefinitions "
        "element."
    ),
)

stub(
    id="SCR 1.34",
    table="B.1",
    name="resetTypesMustBeLinked",
    single_doc_check=False,
    post_config=False,
    description=(
        "All resetTypeRef element values in an element that is referenced in an "
        "fieldDefinitionRef, registerDefinitionRef, registerFileDefinitionRef, "
        "addressBlockDefinitionRef, bankDefinitionRef, memoryMapDefinitionRef, or "
        "memoryRemapDefinitionRef shall occur in externalResetTypeReference element values of "
        "the corresponding externalTypeDefinitions element."
    ),
)

stub(
    id="SCR 1.35",
    table="B.1",
    name="viewsMustBeLinked",
    single_doc_check=False,
    post_config=False,
    description=(
        "All view element values in an element that is referenced in an registerDefinitionRef, "
        "registerFileDefinitionRef, addressBlockDefinitionRef, bankDefinitionRef, "
        "memoryMapDefinitionRef, or memoryRemapDefinitionRef shall occur in "
        "externalViewReference element values of the corresponding externalTypeDefinitions "
        "element."
    ),
)

stub(
    id="SCR 1.36",
    table="B.1",
    name="fieldSliceReference",
    single_doc_check=False,
    post_config=True,
    description=(
        "A fieldSlice in a fieldMap or mode shall reference an existing slice of a field in "
        "the encapsulating component."
    ),
)

stub(
    id="SCR 1.37",
    table="B.1",
    name="portSliceReference",
    single_doc_check=False,
    post_config=True,
    description=(
        "A portSlice in a fieldMap or mode shall reference an existing slice of a port in the "
        "encapsulating component."
    ),
)

stub(
    id="SCR 1.38",
    table="B.1",
    name="PowerDomainIntRef",
    single_doc_check=False,
    post_config=False,
    description=(
        "In a powerDomainLink, the externalPowerDomainReference attribute shall reference a "
        "powerDomain defined on the component referenced by this instance."
    ),
)

stub(
    id="SCR 1.39",
    table="B.1",
    name="PowerDomainExtRef",
    single_doc_check=False,
    post_config=False,
    description=(
        "In a powerDomainLink, the externalPowerDomainRef attribute (resolved expression) "
        "shall reference a powerDomain defined on the component referencing this design (or "
        "referencing a designConfig that references this design)."
    ),
)

stub(
    id="SCR 1.40",
    table="B.1",
    name="fieldMapNoAlias",
    single_doc_check=False,
    post_config=False,
    description="A fieldMap shall not reference a field that is an alias of another field.",
)

stub(
    id="SCR 1.41",
    table="B.1",
    name="NoPowDomRefInAbsDefPort",
    single_doc_check=True,
    post_config=False,
    description=(
        "An abstraction definition port shall not contain an isPowerEn qualifier with a "
        "powerDomainRef attribute."
    ),
)

def _hierarchy_children(
    library: "Library", root: ipxact.Design, kind: str, vlnv: ipxact.VLNV
) -> Iterator[Tuple[str, str, ipxact.VLNV]]:
    """The documents a design-hierarchy document refers to by VLNV, as (step text, kind, VLNV): a
    design's component instances, and the design each hierarchical view of a component
    instantiates, through its designInstantiationRef or, without one, through the design
    configuration of its designConfigurationInstantiationRef (6.15.1.2, as link() reads it). The
    root design is used as given, as it need not be in the library. A document missing from the
    library has none: other rules report it.
    """
    if kind == "design":
        design = root if vlnv == root.vlnv else library.get_design(vlnv)
        for instance in design.component_instances if design is not None else []:
            yield f"instance '{instance.instance_name}' of component", "component", instance.component_ref.vlnv
        return
    if kind == "designConfiguration":
        configuration = library.get_design_configuration(vlnv)
        if configuration is not None and configuration.design_ref is not None:
            yield "design", "design", configuration.design_ref.vlnv
        return
    component = library.get_component(vlnv)
    model = component.model if component is not None else None
    if model is None:
        return
    design_instantiations = {i.name: i for i in model.design_instantiations}
    configuration_instantiations = {i.name: i for i in model.design_configuration_instantiations}
    for view in model.views:
        if view.design_instantiation_ref is not None:
            design_instantiation = design_instantiations.get(view.design_instantiation_ref)
            if design_instantiation is not None:
                yield f"view '{view.name}': design", "design", design_instantiation.design_ref.vlnv
        elif view.design_configuration_instantiation_ref is not None:
            configuration_instantiation = configuration_instantiations.get(view.design_configuration_instantiation_ref)
            if configuration_instantiation is not None:
                yield (
                    f"view '{view.name}': design configuration",
                    "designConfiguration",
                    configuration_instantiation.design_configuration_ref.vlnv,
                )


@rule(
    id="SCR 1.42",
    table="B.1",
    name="nonCircularVLNVReferences",
    single_doc_check=False,
    post_config=True,
    description="VLNV references in a design hierarchy shall not lead to circular referencing.",
)
def _check_hierarchy_not_circular(linked: "LinkedDesign") -> Iterator[Diagnostic]:
    """Walks the design hierarchy below the linked design, depth first, through the library
    (_hierarchy_children), and reports each reference back to a document on the path to it, once
    for each loop. Every hierarchical view counts, not only the one a design configuration
    selects: the references are circular either way.
    """
    library = linked.library
    path: List[Tuple[str, str, ipxact.VLNV]] = []  # (step text, kind, VLNV) from the linked design
    on_path: Dict[Tuple[str, ipxact.VLNV], int] = {}
    done: Set[Tuple[str, ipxact.VLNV]] = set()
    loops: List[str] = []

    def visit(step: str, kind: str, vlnv: ipxact.VLNV) -> None:
        key = (kind, vlnv)
        if key in on_path:
            steps = path[on_path[key] :] + [(step, kind, vlnv)]
            loops.append(" -> ".join(f"{text} {v}" for text, _, v in steps))
            return
        if key in done:
            return
        on_path[key] = len(path)
        path.append((step, kind, vlnv))
        for child in _hierarchy_children(library, linked.design, kind, vlnv):
            visit(*child)
        path.pop()
        del on_path[key]
        done.add(key)

    visit("design", "design", linked.vlnv)
    for loop in loops:
        yield Diagnostic(
            message=f"the design hierarchy refers back to itself: {loop}",
            severity=Severity.ERROR,
            location=str(linked.vlnv),
            rule_id="SCR 1.42",
            rule_name="nonCircularVLNVReferences",
        )

stub(
    id="SCR 1.43",
    table="B.1",
    name="fieldReferenceArrayIndices",
    single_doc_check=False,
    post_config=False,
    description=(
        "In a fieldReferenceGroup, an indices element shall contain an index for each array "
        "dimension or shall not be present to reference the whole array. The total number of "
        "field elements referenced in the fieldReferenceGroup shall match the total number of "
        "field elements in the referencing field such that both can be linearized and the "
        "elements of the referencing and referenced field can be paired by the linear index "
        "value."
    ),
)
