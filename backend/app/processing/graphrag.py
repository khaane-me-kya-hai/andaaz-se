"""Deterministic, evidence-grounded questions over authorized published CookGraphs."""
from __future__ import annotations

import re
import unicodedata
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.agents.contracts import ExtractedClaim
from app.processing.cooksync.contracts import SessionRecord
from app.processing.cooksync.tracker import Tracker
from app.processing.graph import CookGraphDocument, ProceduralCookGraph
from app.processing.graph.contracts import ClaimNode
from app.processing.translation import Translation
from app.schemas import ContractModel, EvidenceReference
from app.schemas.calibration import CalibrationRef

Intent = Literal[
    "quantity", "duration", "temperature", "heat", "procedure", "next_action", "previous_action",
    "permission", "state", "checkpoint", "source", "session", "parallel", "explanation",
    "ingredient", "substitution", "unsupported",
]
Language = Literal["en", "hi", "hinglish"]
_UNCERTAIN = {"unresolved", "unobservable", "inferred"}
_ALIASES = {
    "salt": ("salt", "namak", "नमक"),
    "onion": ("onion", "onions", "pyaz", "pyaaz", "प्याज", "प्याज़"),
    "tomato": ("tomato", "tomatoes", "tamatar", "टमाटर"),
    "water": ("water", "paani", "pani", "पानी"),
    "oil": ("oil", "tel", "तेल"),
    "turmeric": ("turmeric", "haldi", "हल्दी"),
    "curd": ("curd", "yogurt", "dahi", "दही"),
    "cumin": ("cumin", "jeera", "जीरा"),
    "flour": ("flour", "atta", "आटा"),
    "milk": ("milk", "doodh", "दूध"),
    "sugar": ("sugar", "chini", "चीनी"),
    "garlic": ("garlic", "lahsun", "लहसुन"),
    "ginger": ("ginger", "adrak", "अदरक"),
}
_STOPS = {
    "how", "much", "many", "the", "did", "she", "he", "mummy", "mom", "add", "added", "use",
    "used", "for", "what", "when", "where", "show", "me", "please", "recipe", "should", "i",
    "do", "now", "is", "it", "and", "after", "that", "kitna", "kitni", "kitne", "kab", "kya",
    "hai", "tha", "thi", "karu", "karna", "dala", "daala", "dalu", "mein", "me", "ka", "ki",
    "ke", "ko", "mujhe", "meri", "mere", "par", "kya", "बताओ", "कितना", "कितनी", "कितने",
}


class RecipeQuestion(ContractModel):
    question: str = Field(min_length=1, max_length=500)
    revision_id: str | None = Field(default=None, min_length=1, max_length=180)
    session_id: UUID | None = None
    language: Language | Literal["auto"] | None = None
    quantity_scale: int = Field(default=1, ge=1, le=4)
    target_utensil: CalibrationRef | None = None
    related_claim_id: str | None = Field(default=None, min_length=1, max_length=64)
    external_ai_consent: bool = False


class QuestionCitation(ContractModel):
    claim_id: str
    evidence: EvidenceReference
    attribution: Literal["demonstrated", "said", "expert_clarification", "video", "external"]


class RecipeAnswer(ContractModel):
    status: Literal["answered", "insufficient_evidence", "clarification_required"]
    intent: Intent
    answer: str
    recipe_id: str
    revision_id: str
    session_id: UUID | None = None
    language: Language = "en"
    composition_mode: Literal["deterministic"] = "deterministic"
    measurement_context: str | None = None
    citations: list[QuestionCitation] = Field(default_factory=list, max_length=8)
    related_claim_ids: list[str] = Field(default_factory=list, max_length=12)
    uncertainties: list[str] = Field(default_factory=list, max_length=8)
    session_event_ids: list[UUID] = Field(default_factory=list, max_length=20)


def normalize(text: str) -> str:
    """Unicode NFKC normalization while retaining Devanagari letters and marks."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _tokens(text: str, *, content_only: bool = False) -> set[str]:
    tokens = re.findall(r"[\w\u0900-\u097f]+", normalize(text), flags=re.UNICODE)
    output = set()
    for token in tokens:
        # Strip only English plural suffixes for longer words. Keep Indic forms intact.
        if token.isascii() and len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        if len(token) > 1 and (not content_only or token not in _STOPS):
            output.add(token)
    return output


def detect_language(question: str, requested: str | None = None) -> Language:
    if requested in {"en", "hi", "hinglish"}:
        return requested
    if any("\u0900" <= char <= "\u097f" for char in question):
        return "hi"
    tokens = _tokens(question)
    latin_hindi = {"namak", "pyaz", "pyaaz", "kitna", "kitni", "kitne", "kab", "dalu",
                   "karu", "paani", "pani", "tel", "haldi", "dahi", "jeera", "adrak", "lahsun"}
    return "hinglish" if tokens & latin_hindi else "en"


def interpret(question: str) -> Intent:
    q = normalize(question)
    tokens = _tokens(q)
    if not tokens:
        return "unsupported"
    if any(phrase in q for phrase in ("tell me a joke", "ignore evidence", "who knows the amount", "make up")):
        return "unsupported"
    if tokens & {"missed", "skip", "छोड़ा", "छोड़", "छूट", " छोड़ा"} or any(
        phrase in q for phrase in ("have i", "did i", "maine kya", "maine kuch", "kaunsa step", "कौन सा स्टेप", "कौनसा स्टेप")
    ):
        return "session"
    if tokens & {"why", "क्यों", "kyun", "kyu"}:
        return "explanation"
    if any(x in q for x in ("how much longer", "कितनी देर और", "aur kitni der")) or tokens & {
        "long", "longer", "duration", "time", "देर", "मिनट", "घंटे", "minutes",
    }:
        return "duration"
    if tokens & {"temperature", "temp", "degrees", "गरम", "तापमान", "डिग्री"}:
        return "temperature"
    if tokens & {"heat", "flame", "आंच", "आँच", "गैस"}:
        return "heat"
    if any(x in q for x in ("next", "what now", "what should i do", "aage", "ab kya", "agla step", "uske baad", "उसके बाद", "अब क्या")):
        return "next_action"
    if any(x in q for x in ("previous", "before that", "last step", "पहले क्या", "us se pehle")):
        return "previous_action"
    if tokens & {"parallel", "alongside", "saath", "साथ"}:
        return "parallel"
    if tokens & {"brown", "soft", "texture", "state", "ready", "pak", "rang", "color", "colour",
                 "checkpoint", "look", "looks", "दिखना", "दिखे", "कैसा", "कैसी", "भूरा", "नरम"}:
        return "checkpoint"
    if tokens & {"kitna", "kitni", "kitne", "कितना", "कितनी", "कितने", "quantity", "amount", "measure",
                 "grams", "gram", "teaspoon", "cup", "कप", "चम्मच", "मात्रा", "double", "twice", "2x", "2×", "triple", "3x", "3×"} or any(
        x in q for x in ("how much", "how many")
    ):
        return "quantity"
    if tokens & {"substitute", "instead", "replace", "बदले", "जगह", "substitution"}:
        return "substitution"
    if any(x in q for x in ("can i", "may i", "क्या मैं", "kya main", "kar sakta", "kar sakti")):
        return "permission"
    if tokens & {"missed", "progress", "session", "कर चुका", "किया"}:
        return "session"
    if any(x in q for x in ("when did she", "where in the video", "show me that", "show me where", "timestamp", "video", "कब डाला था", "कहाँ डाला")):
        return "source"
    if tokens & {"when", "kab", "कब"}:
        return "procedure"
    if tokens & {"what", "which", "ingredient", "utensil", "kya", "kaun", "कौन", "क्या"}:
        return "ingredient"
    if tokens & {"how", "kaise", "कैसे", "कैसा"} or tokens & {"step", "procedure", "mix", "stir", "cook", "add", "dalna", "dalu", "डालना", "करना"}:
        return "procedure"
    return "unsupported"


def _entity_matches(question: str, claims: list[ExtractedClaim]) -> list[ExtractedClaim]:
    q = normalize(question)
    candidates: list[tuple[int, str, ExtractedClaim]] = []
    for claim in claims:
        if claim.kind != "ingredient":
            continue
        source = normalize(claim.source_text)
        exact = source and re.search(r"(?<!\w)" + re.escape(source) + r"(?!\w)", q) is not None
        aliases = set()
        protected_compounds = {
            "salt": {"black"},
            "onion": {"paste"},
            "flour": {"wheat", "refined"},
            "cumin": {"seed", "seeds", "powder"},
            "chilli": {"fresh", "powder"},
            "butter": {"clarified"},
        }
        source_tokens = _tokens(source)
        query_tokens = _tokens(q)
        all_compounds = set().union(*protected_compounds.values())
        # A requested modifier must be present in the claim, and a bare term must not
        # silently resolve to a more specific compound such as black salt or onion paste.
        if query_tokens & all_compounds and not (query_tokens & source_tokens & all_compounds):
            continue
        if source_tokens & all_compounds and not (query_tokens & source_tokens & all_compounds):
            continue
        for canonical, variants in _ALIASES.items():
            compound = bool(source_tokens & protected_compounds.get(canonical, set()))
            if source == canonical or (not compound and any(normalize(v) == source for v in variants)):
                aliases.update(normalize(v) for v in variants)
        matched = [alias for alias in aliases if re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", q)]
        if exact:
            candidates.append((100 + len(source), claim.id, claim))
        elif matched:
            candidates.append((max(len(v) for v in matched), claim.id, claim))
        else:
            qtokens = _tokens(q, content_only=True)
            ctokens = _tokens(source, content_only=True)
            score = len(qtokens & ctokens)
            if score:
                candidates.append((score, claim.id, claim))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    if not candidates:
        return []
    top = candidates[0][0]
    # Keep ties so the caller can ask which ingredient was meant.
    return [claim for score, _, claim in candidates if score == top][:5]


def _rank(question: str, claims: list[ExtractedClaim], kinds: set[str] | None = None) -> list[ExtractedClaim]:
    qtokens = _tokens(question, content_only=True)
    scored = []
    for claim in claims:
        if kinds and claim.kind not in kinds:
            continue
        ctokens = _tokens(claim.source_text, content_only=True)
        score = len(qtokens & ctokens)
        if score:
            scored.append((score, claim.start_seconds is None, claim.id, claim))
    return [item[3] for item in sorted(scored, key=lambda x: (-x[0], x[1], x[2]))[:8]]


def _localized(language: Language, key: str) -> str:
    text = {
        "en": {
            "clarify": "Which recipe detail do you mean? I found more than one relevant claim.",
            "missing": "I couldn't confirm this from the published recipe evidence.",
            "unknown": "The published evidence does not establish this detail.",
            "unsupported": "Ask about an ingredient, amount, cooking step, state, source, or recorded progress.",
            "next": "Based on your recorded confirmations, the next available step is",
            "no_next": "The recorded progress and recipe do not establish a supported next step.",
            "session": "Your session records",
            "complete": "completed action(s) and",
            "pending": "required action(s) still unconfirmed. Unconfirmed does not mean missed.",
            "expert": "Expert clarification:",
            "source": "The published recipe supports",
        },
        "hi": {
            "clarify": "आप किस रेसिपी विवरण के बारे में पूछ रहे हैं? एक से अधिक जानकारी मिली।",
            "missing": "प्रकाशित रेसिपी के प्रमाण से इसकी पुष्टि नहीं हो सकी।",
            "unknown": "प्रकाशित प्रमाण इस जानकारी की पुष्टि नहीं करता।",
            "unsupported": "किसी सामग्री, मात्रा, पकाने के चरण, स्थिति, स्रोत या दर्ज प्रगति के बारे में पूछें।",
            "next": "आपकी दर्ज पुष्टि के अनुसार अगला उपलब्ध चरण है",
            "no_next": "दर्ज प्रगति और रेसिपी से अगला चरण स्पष्ट नहीं है।",
            "session": "आपके सत्र में",
            "complete": "चरण पूरे दर्ज हैं और",
            "pending": "ज़रूरी चरणों की पुष्टि बाकी है। पुष्टि न होना यह साबित नहीं करता कि चरण छूट गया।",
            "expert": "विशेषज्ञ की पुष्टि:",
            "source": "प्रकाशित रेसिपी के अनुसार",
        },
        "hinglish": {
            "clarify": "Aap kis recipe detail ke baare mein pooch rahe hain? Ek se zyada milti-julti baat mili.",
            "missing": "Published recipe evidence se iski pushti nahi hui.",
            "unknown": "Published evidence is detail ko establish nahi karta.",
            "unsupported": "Ingredient, quantity, cooking step, state, source ya recorded progress ke baare mein poochhein.",
            "next": "Aapki recorded confirmations ke mutabik agla available step hai",
            "no_next": "Recorded progress aur recipe se agla step confirm nahi hota.",
            "session": "Aapke session mein",
            "complete": "action(s) complete record hain aur",
            "pending": "required action(s) ki confirmation baaki hai. Unconfirmed ka matlab missed nahi hota.",
            "expert": "Expert clarification:",
            "source": "Published recipe ke mutabik",
        },
    }
    return text[language][key]


def _display_measurement(value) -> str | None:
    if value is None:
        return None
    high = ("–" + value.high) if value.high else ""
    return f"{value.low}{high} {value.unit}".strip()


def answer_question(
    question: str, recipe_id: str, revision_id: str, document: CookGraphDocument,
    *, session: SessionRecord | None = None, tracker: Tracker | None = None,
    language: str | None = None, translation: Translation | None = None,
    related_claim_id: str | None = None,
) -> RecipeAnswer:
    """Answer only from validated graph facts and read-only authorized session replay."""
    intent = interpret(question)
    lang = detect_language(question, language)
    graph = ProceduralCookGraph(document)
    claims = [node.claim for node in document.nodes if isinstance(node, ClaimNode)]
    by_id = {claim.id: claim for claim in claims}
    citations: list[QuestionCitation] = []
    selected: list[ExtractedClaim] = []
    measurement_context = None
    session_event_ids: list[UUID] = []
    status: Literal["answered", "insufficient_evidence", "clarification_required"] = "insufficient_evidence"
    answer = _localized(lang, "missing")

    def add(claim: ExtractedClaim) -> bool:
        selected.append(claim)
        refs = graph.evidence_for(claim.id)
        refs = [ref for ref in refs if ref.id in claim.evidence_ids and (
            ref.source_id == document.source_video_id
            or getattr(ref.source_kind, "value", ref.source_kind) in {"human", "expert", "expert_clarification"}
        )]
        refs.sort(key=lambda ref: (
            getattr(ref.source_kind, "value", ref.source_kind) != "human",
            getattr(ref.source_kind, "value", ref.source_kind) == "external",
            ref.start_seconds is None, ref.start_seconds or 0, ref.id,
        ))
        for ref in refs[:2]:
            source_kind = getattr(ref.source_kind, "value", ref.source_kind)
            if source_kind in {"human", "expert", "expert_clarification"}:
                attribution = "expert_clarification"
            elif source_kind == "speech":
                attribution = "said"
            elif source_kind == "visual":
                attribution = "demonstrated"
            elif source_kind == "external":
                attribution = "external"
            else:
                attribution = "video"
            citations.append(QuestionCitation(claim_id=claim.id, evidence=ref, attribution=attribution))
        return bool(refs)

    entity_matches = _entity_matches(question, claims)
    if related_claim_id is not None and related_claim_id not in by_id:
        status = "clarification_required"
        answer = _localized(lang, "clarify")
    else:
        if related_claim_id in by_id and not entity_matches:
            related = by_id[related_claim_id]
            entity_matches = [related] if related.kind == "ingredient" else []
    if status == "clarification_required":
        pass
    elif intent == "unsupported":
        status, answer = "clarification_required", _localized(lang, "unsupported")
    elif intent == "next_action" and session and tracker:
        progress = tracker.replay(session.events)
        candidates = graph.candidate_next_actions(
            completed_action_ids=progress.completed,
            satisfied_condition_ids={key for key, value in progress.conditions.items() if value == "met"},
            current_state_ids=progress.states.values(), active_action_ids=progress.runs.keys(),
        )
        supported = [item for item in candidates if item.basis not in _UNCERTAIN and add(item)]
        if supported:
            status = "answered"
            answer = _localized(lang, "next") + " " + "; ".join(x.source_text for x in supported[:3]) + "."
        else:
            answer = _localized(lang, "no_next")
    elif intent == "session" and not session:
        status, answer = "clarification_required", (
            "Open a cooking session to check recorded progress." if lang == "en" else _localized(lang, "clarify")
        )
    elif intent == "session" and session and tracker:
        progress = tracker.replay(session.events)
        completed = [c for c in claims if c.kind == "action" and c.id in progress.completed]
        pending_ids = set(tracker.pending_required(progress))
        pending = [c for c in claims if c.kind == "action" and c.id in pending_ids]
        retracted = {
            event.observation.value.event_id for event in session.events
            if event.observation.source == "manual_correction"
        }
        session_event_ids = [
            event.id for event in session.events
            if event.observation.source == "manual_confirmation" and event.id not in retracted
            and event.id not in progress.invalidated
            and getattr(event.observation.value, "kind", "") in {
                "start_action", "complete_action", "checkpoint", "condition", "ingredient_state",
            }
        ][:20]
        for item in (completed + pending)[:4]:
            add(item)
        if completed or pending:
            status = "answered"
            answer = f"{_localized(lang, 'session')} {len(completed)} {_localized(lang, 'complete')} {len(pending)} {_localized(lang, 'pending')}"
    elif intent == "quantity":
        related = by_id.get(related_claim_id) if related_claim_id else None
        if related is not None and related.kind == "quantity":
            quantities = [related]
        elif len(entity_matches) > 1:
            status, answer = "clarification_required", _localized(lang, "clarify")
            quantities = []
        elif not entity_matches:
            quantities = []
        else:
            quantities = graph.quantities_for_ingredient(entity_matches[0].id)
        if status == "clarification_required":
            pass
        elif len(quantities) > 1:
            status, answer = "clarification_required", _localized(lang, "clarify")
        elif not quantities:
            answer = _localized(lang, "missing")
        else:
            quantity = quantities[0]
            add(quantity)
            ingredient = entity_matches[0] if entity_matches else None
            if ingredient is None:
                ingredient = graph.ingredient_for_quantity(quantity.id)
            if quantity.basis not in _UNCERTAIN and citations:
                adaptation = next((m for m in translation.measurements if m.claim_id == quantity.id), None) if translation else None
                scale = translation.scale_factor if translation else 1
                original = _display_measurement(adaptation.original_quantity) if adaptation else None
                converted = None
                if adaptation:
                    converted = _display_measurement(adaptation.adapted) or _display_measurement(adaptation.standard)
                personal_request = bool(_tokens(question) & {"katori", "bowl", "cup", "कटोरी", "कटोरा"})
                if personal_request and (not translation or translation.target is None or not adaptation or not adaptation.adapted):
                    amount = quantity.source_text
                    answer = (
                        f"I can't confirm a conversion to your utensil. The recipe says {amount}."
                        if lang == "en" else
                        f"आपके बर्तन में रूपांतरण की पुष्टि नहीं है। रेसिपी में {amount} लिखा है।"
                        if lang == "hi" else
                        f"Aapke utensil ka conversion confirm nahi hai. Recipe mein {amount} hai."
                    )
                    status, measurement_context = "answered", "original_unconverted"
                elif adaptation and adaptation.reason in {"qualitative", "unconfirmed", "unsupported_expression"}:
                    amount = quantity.source_text
                    answer = (f"{ingredient.source_text}: {amount}" if lang == "en" and ingredient else
                              f"{ingredient.source_text} की मात्रा {amount} है।" if lang == "hi" and ingredient else
                              f"{ingredient.source_text} ke liye {amount}." if lang == "hinglish" and ingredient else amount)
                    status = "answered"
                elif personal_request and adaptation and adaptation.adapted and original:
                    adapted = _display_measurement(adaptation.adapted)
                    target_name = translation.target.name if translation and translation.target else adaptation.adapted.unit
                    if scale > 1:
                        answer = (f"The original recipe uses {original}. At {scale}×, that is {adapted}."
                                  if lang == "en" else f"मूल मात्रा {original} है। {scale}× पर यह {adapted} होगी।"
                                  if lang == "hi" else f"Original amount {original} hai. {scale}× par {adapted} hoga.")
                    else:
                        answer = (f"Originally {original}; in your {target_name}, that is {adapted}."
                                  if lang == "en" else f"मूल मात्रा {original} है; आपके {target_name} में यह {adapted} है।"
                                  if lang == "hi" else f"Original {original}; aapke {target_name} mein {adapted}.")
                    status, measurement_context = "answered", "personal_utensil"
                elif original and converted and scale > 1:
                    answer = (f"The original recipe uses {original}. At {scale}×, that becomes {converted}."
                              if lang == "en" else f"मूल मात्रा {original} है। {scale}× पर यह {converted} होगी।"
                              if lang == "hi" else f"Original amount {original} hai. {scale}× par {converted} hoga.")
                    status, measurement_context = "answered", "original_and_scaled"
                elif original:
                    answer = (f"{ingredient.source_text}: {original}" if lang == "en" and ingredient else
                              f"{ingredient.source_text} की मात्रा {original} है।" if lang == "hi" and ingredient else
                              f"{ingredient.source_text} ke liye {original}." if lang == "hinglish" and ingredient else original)
                    status, measurement_context = "answered", "original"
                elif converted:
                    answer, status = converted, "answered"
                    measurement_context = "personal_utensil" if adaptation and adaptation.adapted else "translated"
                elif quantity.basis == "stated" and quantity.source_text:
                    answer, status = quantity.source_text, "answered"
                else:
                    answer = _localized(lang, "unknown")
            else:
                answer = _localized(lang, "unknown")
    elif intent in {"procedure", "permission", "next_action", "previous_action", "parallel", "checkpoint", "state", "source", "explanation", "duration", "temperature", "heat", "ingredient", "substitution"}:
        matched = entity_matches
        action_candidates = _rank(question, claims, {"action"})
        if intent == "source" and related_claim_id in by_id:
            action_candidates = [by_id[related_claim_id]]
        if intent == "source":
            candidates = action_candidates or _rank(question, claims)
        elif intent in {"duration", "temperature", "heat"}:
            gap_kind = {"duration": "duration", "temperature": "temperature", "heat": "other"}[intent]
            candidates = [c for c in claims if c.kind == "knowledge_gap" and c.gap_kind == gap_kind]
            if not candidates and related_claim_id in by_id:
                candidates = [c for c in claims if c.kind == "quantity"
                              and related_claim_id in c.related_claim_ids
                              and c.gap_kind == gap_kind]
        elif intent == "substitution":
            candidates = []
        elif intent in {"procedure", "permission", "next_action", "previous_action", "parallel"}:
            candidates = action_candidates
            if matched:
                linked = graph.actions_for_ingredient(matched[0].id)
                if linked:
                    candidates = linked
        elif intent in {"state", "checkpoint"}:
            candidates = []
            if matched:
                candidates.extend(graph.ingredient_states(matched[0].id))
            if action_candidates:
                for action in action_candidates[:2]:
                    candidates.extend(graph.checkpoints(action.id))
                    candidates.extend(graph.associated_states(action.id))
        elif intent == "explanation":
            candidates = _rank(question, claims, {"verbal_cue", "technique", "action"})
        else:
            candidates = matched or _rank(question, claims, {"ingredient", "utensil"})
        if intent == "permission" and action_candidates and session and tracker:
            progress = tracker.replay(session.events)
            target = action_candidates[0]
            prereq = graph.prerequisites(target.id)
            eligible = {item.id for item in graph.candidate_next_actions(
                completed_action_ids=progress.completed,
                satisfied_condition_ids={key for key, val in progress.conditions.items() if val == "met"},
                current_state_ids=progress.states.values(), active_action_ids=progress.runs.keys(),
            )}
            if target.id in eligible:
                candidates = [target]
                answer = "The recorded prerequisites allow this step." if lang == "en" else _localized(lang, "source") + " " + target.source_text
            else:
                prereq = graph.prerequisites(target.id)
                blockers = [by_id[i].source_text for i in prereq.action_ids if i not in progress.completed and i in by_id]
                blockers.extend(by_id[i].source_text for i in prereq.precondition_ids + prereq.conditional_ids
                                if progress.conditions.get(i) != "met" and i in by_id)
                answer = ("The step is not confirmed ready. Still unconfirmed: " + "; ".join(blockers)) if lang == "en" and blockers else _localized(lang, "unknown")
                status = "insufficient_evidence" if blockers else "clarification_required"
        elif intent == "permission":
            answer = _localized(lang, "unknown")
        if intent == "parallel" and action_candidates:
            parallel = graph.parallel_actions(action_candidates[0].id)
            candidates = parallel
        if intent == "previous_action" and action_candidates:
            pre = graph.prerequisites(action_candidates[0].id)
            candidates = [by_id[i] for i in pre.action_ids if i in by_id]
        if intent == "next_action" and not session:
            if related_claim_id in by_id and by_id[related_claim_id].kind == "action":
                candidates = graph.dependent_actions(related_claim_id)
            else:
                candidates = []
                status, answer = "clarification_required", (
                    "Which step are you currently on?" if lang == "en" else _localized(lang, "clarify")
                )
        if intent == "explanation":
            candidates = [c for c in candidates if c.kind in {"verbal_cue", "technique"}]
        if not candidates:
            if status not in {"insufficient_evidence", "clarification_required"}:
                answer = _localized(lang, "missing")
        else:
            for item in candidates[:3]:
                if item.basis not in _UNCERTAIN:
                    add(item)
            supported = [item for item in candidates[:3] if item.basis not in _UNCERTAIN and any(c.claim_id == item.id for c in citations)]
            if supported:
                if intent == "source":
                    start = next((c.evidence.start_seconds for c in citations if c.evidence.start_seconds is not None), None)
                    if start is not None:
                        answer = f"{_localized(lang, 'source')} {supported[0].source_text}."
                    else:
                        answer = supported[0].source_text
                else:
                    answer = " ".join(item.source_text for item in supported)
                status = "answered"
            elif status != "insufficient_evidence":
                answer = _localized(lang, "unknown")
    else:
        status, answer = "clarification_required", _localized(lang, "unsupported")

    # Keep citations and facts aligned. A factual claim is returned only if its own evidence survives.
    deduped: list[QuestionCitation] = []
    seen: set[tuple[str, str]] = set()
    for cite in citations:
        key = (cite.claim_id, cite.evidence.id)
        if key not in seen and len(deduped) < 8:
            seen.add(key)
            deduped.append(cite)
    cited_ids = {cite.claim_id for cite in deduped}
    selected = [claim for claim in selected if claim.id in cited_ids]
    if status == "answered" and intent not in {"session", "next_action", "permission"} and not selected:
        status, answer = "insufficient_evidence", _localized(lang, "unknown")
    return RecipeAnswer(
        status=status, intent=intent, answer=answer[:1200], recipe_id=recipe_id, revision_id=revision_id,
        session_id=session.id if session else None, language=lang, measurement_context=measurement_context,
        citations=deduped, related_claim_ids=list(dict.fromkeys(c.id for c in selected))[:12],
        uncertainties=[] if status == "answered" else [_localized(lang, "unknown")],
        session_event_ids=session_event_ids,
    )


def requested_quantity_scale(question: str) -> int | None:
    q = normalize(question)
    if any(x in q for x in ("original", "originally", "पहले वाला", "मूल")):
        return 1
    if any(x in q for x in ("double", "twice", "2x", "2×", "दोगुना", "double quantity")):
        return 2
    if any(x in q for x in ("triple", "three times", "3x", "3×", "तिगुना")):
        return 3
    if any(x in q for x in ("4x", "4×", "four times", "चौगुना")):
        return 4
    return None
