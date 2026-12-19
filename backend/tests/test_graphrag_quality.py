"""Synthetic end-to-end answer benchmark over five independent CookGraph fixtures."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.agents.contracts import ExtractedClaim
from app.processing.graph import CookGraphDocument, ProceduralCookGraph
from app.processing.graph.contracts import ClaimNode, EvidenceNode, ProceduralEdge, claim_node_id, evidence_node_id
from app.processing.graphrag import answer_question
from app.processing.translation import translate_recipe
from app.schemas import EvidenceReference, Quantity


FIXTURES = [
    ("salt", "नमक", "namak", "5 g"),
    ("onion", "प्याज", "pyaz", "2 g"),
    ("tomato", "टमाटर", "tamatar", "3 g"),
    ("water", "पानी", "paani", "100 ml"),
    ("cumin", "जीरा", "jeera", "1 g"),
]


def synthetic_graph(index, name, hindi, hinglish, amount):
    video = f"video-{index}"
    claims = [
        ExtractedClaim(id="ingredient", kind="ingredient", basis="stated", source_text=name,
            evidence_ids=["ingredient-e"], related_claim_ids=[], evidence=[
                EvidenceReference(id="ingredient-e", source_kind="speech", source_id=video, start_seconds=0.5,
                    end_seconds=1.0, excerpt=name)],
            source_event_ids=["event-i"], start_seconds=0.5),
        ExtractedClaim(id="quantity", kind="quantity", basis="stated", source_text=amount,
            evidence_ids=["quantity-e"], related_claim_ids=["ingredient"], evidence=[
                EvidenceReference(id="quantity-e", source_kind="speech", source_id=video, start_seconds=1.2,
                    end_seconds=1.8, excerpt=amount)],
            source_event_ids=["event-q"], start_seconds=1.2,
            quantity=Quantity(amount=amount.split()[0], unit=amount.split()[1], qualifier="exact", source_text=amount)),
        ExtractedClaim(id="action", kind="action", basis="stated", source_text=f"Add {name}",
            evidence_ids=["action-e"], related_claim_ids=["ingredient"], evidence=[
                EvidenceReference(id="action-e", source_kind="speech", source_id=video, start_seconds=2.0,
                    end_seconds=3.0, excerpt=f"Add {name}")],
            source_event_ids=["event-a"], start_seconds=2.0),
        ExtractedClaim(id="state", kind="ingredient_state", basis="observed", source_text=f"{name} is ready",
            evidence_ids=["state-e"], related_claim_ids=["ingredient"], evidence=[
                EvidenceReference(id="state-e", source_kind="visual", source_id=video, start_seconds=3.2,
                    end_seconds=4.0, excerpt=f"{name} is ready")],
            source_event_ids=["event-s"], start_seconds=3.2),
        ExtractedClaim(id="checkpoint", kind="checkpoint", basis="observed", source_text=f"{name} looks ready",
            evidence_ids=["checkpoint-e"], related_claim_ids=["action"], evidence=[
                EvidenceReference(id="checkpoint-e", source_kind="visual", source_id=video, start_seconds=4.2,
                    end_seconds=5.0, excerpt=f"{name} looks ready")],
            source_event_ids=["event-c"], start_seconds=4.2),
    ]
    nodes = [ClaimNode(id=claim_node_id(c.id), claim=c) for c in claims]
    refs = [c.evidence[0] for c in claims]
    nodes.extend(EvidenceNode(id=evidence_node_id(ref.id), reference=ref) for ref in refs)
    edges = []
    for claim in claims:
        ref = claim.evidence[0]
        edges.append(ProceduralEdge(id=f"supports-{claim.id}", source=claim_node_id(claim.id),
            target=evidence_node_id(ref.id), relation="supports", claim_id=claim.id))
    edges.extend([
        ProceduralEdge(id="quantity-link", source=claim_node_id("ingredient"), target=claim_node_id("quantity"),
            relation="has_quantity", claim_id="quantity"),
        ProceduralEdge(id="action-link", source=claim_node_id("action"), target=claim_node_id("ingredient"),
            relation="uses_ingredient", claim_id="action"),
        ProceduralEdge(id="state-link", source=claim_node_id("ingredient"), target=claim_node_id("state"),
            relation="has_state", claim_id="state"),
        ProceduralEdge(id="checkpoint-link", source=claim_node_id("action"), target=claim_node_id("checkpoint"),
            relation="has_checkpoint", claim_id="checkpoint"),
    ])
    graph = CookGraphDocument(schema_version=1, id=f"graph-{index}", source_video_id=video, job_id=f"job-{index}",
        extraction_status="draft", nodes=nodes, edges=edges)
    return graph


def benchmark_cases():
    cases = []
    for idx, (english, hindi, hinglish, amount) in enumerate(FIXTURES):
        graph = synthetic_graph(idx, english, hindi, hinglish, amount)
        lang_questions = [
            (f"How much {english}?", "quantity", "answered", "en", amount),
            (f"कितना {hindi} डालना है?", "quantity", "answered", "hi", amount),
            (f"Kitna {hinglish}?", "quantity", "answered", "hinglish", amount),
            (f"What amount of {english} is recorded?", "quantity", "answered", "en", amount),
            (f"Mummy ne {hinglish} kitna dala?", "quantity", "answered", "hinglish", amount),
            (f"How much {english} originally?", "quantity", "answered", "en", amount),
            (f"How do I add {english}?", "procedure", "answered", "en", f"Add {english}"),
            (f"How should I add {hinglish}?", "procedure", "answered", "hinglish", f"Add {english}"),
            (f"What should {english} look like?", "checkpoint", "answered", "en", f"{english} looks ready"),
            (f"What state is {english} in?", "checkpoint", "answered", "en", f"{english} is ready"),
            (f"Show me where she added {english}.", "source", "answered", "en", f"Add {english}"),
            (f"How much {english} for double quantity?", "quantity", "answered", "en", amount),
        ]
        for question, intent, status, language, expected in lang_questions:
            scale = 2 if "double quantity" in question else 1
            translation = translate_recipe(graph.id, graph, [], None, quantity_scale=scale) if intent == "quantity" else None
            cases.append((graph, question, intent, status, language, expected, translation, scale))
        abstain_questions = [
            ("How much saffron?", "quantity"),
            ("How much black salt?", "quantity"),
            ("How much refined flour?", "quantity"),
            ("How much cumin powder?", "quantity"),
            ("How long should I cook?", "duration"),
            ("What temperature should I use?", "temperature"),
            (f"Why did she add {english}?", "explanation"),
            (f"Can I substitute {english} with saffron?", "substitution"),
            ("Did she add saffron?", "procedure"),
            ("What about saffron?", "ingredient"),
            ("How much longer should I cook?", "duration"),
            ("Tell me a joke about cooking.", "unsupported"),
        ]
        for question, intent in abstain_questions:
            cases.append((graph, question, intent, "insufficient_evidence" if intent != "unsupported" else "clarification_required",
                          "en", None, None, 1))
    return cases


CASES = benchmark_cases()


@pytest.mark.parametrize("graph,question,intent,status,language,expected,translation,scale", CASES,
                         ids=lambda value: value if isinstance(value, str) else None)
def test_offline_end_to_end_answer_benchmark(graph, question, intent, status, language, expected, translation, scale):
    result = answer_question(question, graph.id, graph.id, graph, language=language, translation=translation)
    assert result.intent == intent
    assert result.status == status
    assert result.language == language
    if expected is not None:
        wanted = f"{int(expected.split()[0]) * scale} {expected.split()[1]}" if scale > 1 else expected
        assert wanted in result.answer
        assert result.citations
        assert all(c.claim_id in result.related_claim_ids for c in result.citations)
        assert all(c.evidence.source_id == graph.source_video_id for c in result.citations)
    else:
        assert not result.citations


def test_benchmark_contains_120_cases_and_citation_benchmark_is_not_intent_only():
    assert len(CASES) == 120


def test_benchmark_reports_answer_and_citation_quality_by_language():
    metrics = {}
    for graph, question, intent, status, language, expected, translation, scale in CASES:
        result = answer_question(question, graph.id, graph.id, graph, language=language, translation=translation)
        bucket = metrics.setdefault(language, {"total": 0, "status_matches": 0, "supported": 0,
            "supported_cited": 0, "unsupported_uncited": 0})
        bucket["total"] += 1
        bucket["status_matches"] += result.status == status and result.intent == intent
        if expected is not None:
            bucket["supported"] += 1
            bucket["supported_cited"] += bool(result.citations) and all(
                citation.claim_id in result.related_claim_ids
                and citation.evidence.source_id == graph.source_video_id for citation in result.citations)
        elif status != "answered":
            bucket["unsupported_uncited"] += not result.citations

    assert sum(item["total"] for item in metrics.values()) == 120
    for language in ("en", "hi", "hinglish"):
        bucket = metrics[language]
        assert bucket["status_matches"] == bucket["total"]
        assert bucket["supported_cited"] == bucket["supported"]
        assert bucket["unsupported_uncited"] == bucket["total"] - bucket["supported"]

def test_follow_up_uses_validated_claim_context_without_new_entity_text():
    graph = synthetic_graph(20, "salt", "नमक", "namak", "5 g")
    translation = translate_recipe(graph.id, graph, [], None, quantity_scale=2)
    result = answer_question("And for double?", graph.id, graph.id, graph,
        language="auto", translation=translation, related_claim_id="quantity")
    assert result.status == "answered"
    assert "10 g" in result.answer
    assert result.citations and all(c.claim_id == "quantity" for c in result.citations)


def test_next_action_uses_graph_and_does_not_mutate_session():
    from datetime import datetime, timezone
    from uuid import uuid4
    from app.processing.cooksync.contracts import SessionRecord
    from app.processing.cooksync.tracker import Tracker

    graph = synthetic_graph(21, "salt", "नमक", "namak", "5 g")
    session = SessionRecord(id=uuid4(), cook_id="owner", recipe_id="recipe", publication_id="publication",
        revision_id=graph.id, graph_id=graph.id, target=None, created_at=datetime.now(timezone.utc))
    tracker = Tracker(graph, set())
    before = (session.version, list(session.events))
    result = answer_question("What should I do next?", "recipe", graph.id, graph, session=session, tracker=tracker)
    assert result.status == "answered" and "Add salt" in result.answer
    assert result.citations
    assert (session.version, session.events) == before


def test_question_language_is_detected_and_specialized_entities_do_not_fall_back():
    graph = synthetic_graph(22, "salt", "नमक", "namak", "5 g")
    hindi = answer_question("कितना नमक डालना है?", "recipe", graph.id, graph, language="auto")
    hinglish = answer_question("Kitna namak?", "recipe", graph.id, graph, language="auto")
    black_salt = answer_question("How much black salt?", "recipe", graph.id, graph)
    assert hindi.language == "hi" and hindi.status == "answered"
    assert hinglish.language == "hinglish" and hinglish.status == "answered"
    assert black_salt.status == "insufficient_evidence" and not black_salt.citations


@pytest.mark.parametrize("name,question", [
    ("coconut milk", "नारियल का दूध कितना डालना है?"),
    ("teff flakes", "How much teff flakes?"),
    ("சிறுதானியம்", "How much சிறுதானியம்?"),
])
def test_whole_recipe_names_and_shared_aliases(name, question):
    graph = synthetic_graph(23, name, name, name, "5 g")
    result = answer_question(question, "recipe", graph.id, graph)
    assert result.status == "answered" and result.citations


@pytest.mark.parametrize("context", ["ingredient", "quantity"])
@pytest.mark.parametrize("question", ["How much coconut milk?", "How much teff?", "How much milk and teff?"])
def test_named_unknown_never_inherits_prior_amount(context, question):
    graph = synthetic_graph(24, "milk", "दूध", "doodh", "20 ml")
    result = answer_question(question, "recipe", graph.id, graph, related_claim_id=context)
    assert result.status == "insufficient_evidence" and not result.citations


def test_half_batch_original_and_adapted_answer():
    from app.processing.graphrag import requested_quantity_scale
    graph = synthetic_graph(25, "teff", "teff", "teff", "5 g")
    q = "How much teff for half a batch?"
    assert requested_quantity_scale(q) == .5
    result = answer_question(q, "recipe", graph.id, graph,
                             translation=translate_recipe(graph.id, graph, [], None, quantity_scale=.5))
    assert result.measurement_context == "original_and_scaled"
    assert "5 g" in result.answer and "2.5 g" in result.answer and result.citations
