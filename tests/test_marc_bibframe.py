from collections import Counter

import pytest
from pymarc import Field, Indicators, MARCReader, Subfield
from rdflib import RDF, RDFS, Graph, Literal, Namespace
from rdflib.compare import isomorphic
from rdflib.term import Node

from marc_bibframe import (
    DEFAULT_BASE_URI,
    marc_to_graph,
    marc_to_marcxml,
    marcxml_to_graph,
    marcxml_to_rdfxml,
    upstream,
)

from .conftest import FIXTURES

BF = Namespace("http://id.loc.gov/ontologies/bibframe/")
BFLC = Namespace("http://id.loc.gov/ontologies/bflc/")

VERNE = "Verne, Jules, 1828-1905"


def agent(graph: Graph) -> Node:
    """The one bf:Person in the graph: a blank node, or a URI if minted."""
    people = list(graph.subjects(RDF.type, BF.Person))
    assert len(people) == 1
    return people[0]


def test_marc_to_marcxml(verne_marc):
    marcxml = marc_to_marcxml(verne_marc)
    assert marcxml.startswith(b'<?xml version="1.0" encoding="UTF-8"?>')
    assert b'xmlns="http://www.loc.gov/MARC21/slim"' in marcxml
    assert marcxml.count(b"<record>") == 1
    assert b"Verne, Jules," in marcxml


def test_marc_to_marcxml_accepts_a_file_handle(verne_marc, tmp_path):
    path = tmp_path / "verne.mrc"
    path.write_bytes(verne_marc)
    with path.open("rb") as fh:
        assert marc_to_marcxml(fh) == marc_to_marcxml(verne_marc)


def test_marc_to_marcxml_handles_multiple_records(verne_marc):
    marcxml = marc_to_marcxml(verne_marc * 3)
    assert marcxml.count(b"<record>") == 3


def test_marcxml_to_rdfxml_returns_bytes(verne_marcxml):
    rdfxml = marcxml_to_rdfxml(verne_marcxml)
    assert isinstance(rdfxml, bytes)
    assert b"<rdf:RDF" in rdfxml


def test_marcxml_accepts_str_bytes_and_xml_declaration(verne_marcxml):
    """lxml rejects a str carrying an encoding declaration, so we encode first."""
    assert verne_marcxml.startswith("<?xml")
    # Pin the datestamp: the transform stamps the current time into the work's
    # admin metadata, so two unpinned calls differ whenever they straddle a
    # second, which is a coin flip rather than a bug in the encoding handling
    # this test is about.
    stamp = "2026-09-01T00:00:00"
    from_str = marcxml_to_rdfxml(verne_marcxml, generation_datestamp=stamp)
    from_bytes = marcxml_to_rdfxml(
        verne_marcxml.encode("utf-8"), generation_datestamp=stamp
    )
    assert from_str == from_bytes


def test_marcxml_to_graph(verne_marcxml):
    graph = marcxml_to_graph(verne_marcxml)
    assert len(graph) > 0
    assert (agent(graph), RDFS.label, Literal(VERNE)) in graph


@pytest.mark.parametrize(
    ("keep_creator", "add_contributor", "expected_types"),
    [
        (True, False, [BF.PrimaryContribution]),
        (True, True, [BF.PrimaryContribution, BF.Contribution]),
        (False, True, [BF.Contribution]),
    ],
    ids=["1xx-only", "1xx-and-7xx", "7xx-only"],
)
def test_marc_to_graph_contribution_types(
    keep_creator, add_contributor, expected_types
):
    marc = (FIXTURES / "invisible_ceiling_20261125-2731.mrc").read_bytes()
    if not keep_creator or add_contributor:
        [record] = MARCReader(marc)
        assert record is not None
        if not keep_creator:
            record.remove_fields("100")
        if add_contributor:
            record.add_ordered_field(
                Field(
                    tag="700",
                    indicators=Indicators("1", " "),
                    subfields=[Subfield("a", "Example, Jane")],
                )
            )
        marc = record.as_marc()

    graph = marc_to_graph(marc)

    [work] = graph.subjects(RDF.type, BF.Work)
    contributions = list(graph.objects(work, BF.contribution))
    assert Counter(
        tuple(graph.objects(node, RDF.type)) for node in contributions
    ) == Counter((rdf_type,) for rdf_type in expected_types)
    assert all(graph.value(node, BF.agent) for node in contributions)


def test_marc_to_graph_matches_the_two_step_route(verne_marc, verne_marcxml):
    """marc_to_graph is just marc_to_marcxml piped into marcxml_to_graph."""
    # Minted, so that the agent is the same node in both graphs
    direct = marc_to_graph(verne_marc, mint_default_uris=True)
    stepwise = marcxml_to_graph(verne_marcxml, mint_default_uris=True)
    assert len(direct) == len(stepwise)
    assert (agent(direct), RDFS.label, Literal(VERNE)) in stepwise


def test_baseuri_is_used_for_minted_uris(verne_marcxml):
    graph = marcxml_to_graph(
        verne_marcxml, baseuri="https://example.edu/catalog/", mint_default_uris=True
    )
    assert str(agent(graph)).startswith("https://example.edu/catalog/99123456#")


def test_baseuri_defaults_to_the_stylesheet_default(verne_marcxml):
    graph = marcxml_to_graph(verne_marcxml, mint_default_uris=True)
    assert str(agent(graph)).startswith(DEFAULT_BASE_URI)


def test_minted_uris_are_scoped_to_the_record(verne_marcxml):
    """The same person in two records gets two URIs -- see the README."""
    other = verne_marcxml.replace("99123456", "99999999")
    assert agent(marcxml_to_graph(verne_marcxml, mint_default_uris=True)) != agent(
        marcxml_to_graph(other, mint_default_uris=True)
    )


def test_agent_carries_a_marckey_for_reconciling(verne_marcxml):
    """The marcKey keeps subfield structure the flattened rdfs:label loses."""
    graph = marcxml_to_graph(verne_marcxml)
    marc_key = graph.value(agent(graph), BFLC.marcKey)
    assert str(marc_key) == "1001 $aVerne, Jules,$d1828-1905."


def test_idfield_selects_the_record_id(verne_marcxml):
    """Point at a subfield of another field and the minted URIs follow it."""
    tagged = verne_marcxml.replace(
        '<datafield tag="100"',
        '<datafield tag="035" ind1=" " ind2=" ">'
        '<subfield code="a">(OCoLC)ocm12345</subfield>'
        '</datafield><datafield tag="100"',
    )
    graph = marcxml_to_graph(tagged, idfield="035a", mint_default_uris=True)
    assert "OCoLC" in str(agent(graph))


def test_generation_datestamp_makes_output_reproducible(verne_marcxml):
    stamp = "2026-09-01T00:00:00"
    first = marcxml_to_rdfxml(verne_marcxml, generation_datestamp=stamp)
    second = marcxml_to_rdfxml(verne_marcxml, generation_datestamp=stamp)

    assert first == second
    assert stamp.encode() in first


def test_boolean_params_are_passed_as_xpath_not_strings(verne_marcxml):
    """A string "false" is true in XPath, so booleans need true()/false()."""
    on = marcxml_to_rdfxml(verne_marcxml, localfields=True)
    off = marcxml_to_rdfxml(verne_marcxml, localfields=False)
    assert b"<rdf:RDF" in on and b"<rdf:RDF" in off


def test_bcp47_script_is_not_inferred_when_no_script_was_found(russian_marcxml):
    """Regression test for patches/0001-bcp47-require-nonempty-script.patch.

    Pristine v3.1.0 emits the malformed tag "ru-" for this record.
    """
    rdfxml = marcxml_to_rdfxml(russian_marcxml)
    assert b'xml:lang="ru-"' not in rdfxml
    assert b'xml:lang="ru"' in rdfxml


def test_a_series_statement_becomes_one_relation(series_marcxml):
    """A 490 with a $v is converted twice -- see issue #2.

    One 490 describes one series, so the work should get one bf:relation. When
    the field carries an enumeration in $v the transform emits two, and they
    are the same description twice -- identical apart from the blank node
    labels rdflib mints for them.
    """
    graph = marcxml_to_graph(series_marcxml)
    works = list(graph.subjects(RDF.type, BF.Work))
    assert len(works) == 1

    relations = list(graph.objects(works[0], BF.relation))
    first = graph.cbd(relations[0])
    assert all(isomorphic(graph.cbd(rel), first) for rel in relations)
    assert len(relations) == 1


def test_the_instance_gets_the_records_admin_metadata(verne_marcxml):
    """Regression test for patches/0003-instance-admin-metadata.patch.

    Upstream attaches the record's admin metadata to the Work alone, so the
    Instance arrives with none, and a store that treats a resource without
    admin metadata as a stub takes the record's own Instance for one.
    """
    graph = marcxml_to_graph(verne_marcxml)
    [work] = graph.subjects(RDF.type, BF.Work)
    [instance] = graph.subjects(RDF.type, BF.Instance)

    def admin_metadata(subject):
        return [graph.cbd(node) for node in graph.objects(subject, BF.adminMetadata)]

    work_admin, instance_admin = admin_metadata(work), admin_metadata(instance)
    assert work_admin and len(instance_admin) == len(work_admin)
    # the same descriptions, each with blank nodes of its own
    assert all(any(isomorphic(i, w) for w in work_admin) for i in instance_admin)
    assert not set(graph.objects(work, BF.adminMetadata)) & set(
        graph.objects(instance, BF.adminMetadata)
    )


def test_upstream_records_what_is_vendored():
    info = upstream()
    assert info["repository"] == "https://github.com/lcnetdev/marc2bibframe2"
    assert info["tag"].startswith("v")
    assert len(info["commit"]) == 40


def test_unreadable_marc_is_an_error():
    with pytest.raises(ValueError):
        marc_to_marcxml(b"this is not a MARC record")
