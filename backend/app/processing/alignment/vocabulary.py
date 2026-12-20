"""Recipe-independent, exact token and phrase aliases for RecipeAlign.

The source text stays untouched. Never stem arbitrary substrings, translate a
quantity, or cache a user's narration. Longest phrases mask their components.
"""

from __future__ import annotations

import re
import unicodedata

# Each key is itself an accepted term. Use explicit forms for ambiguous roots.
_FOODS = {
    "onion": "onions|pyaz|pyaaz|प्याज|प्याज़",
    "tomato": "tomatoes|tamatar|टमाटर",
    "carrot": "carrots|gajar|gaajar|गाजर|गाजरें|गाजरों",
    "potato": "potatoes|aloo|alu|आलू",
    "sweet potato": "sweet potatoes|shakarkand|शकरकंद",
    "pea": "peas|matar|मटर",
    "spinach": "palak|पालक",
    "cauliflower": "gobi|gobhi|फूलगोभी|फूल गोभी",
    "cabbage": "patta gobhi|पत्ता गोभी|पत्तागोभी",
    "okra": "bhindi|भिंडी|भिन्डी",
    "eggplant": "brinjal|baingan|बैंगन",
    "capsicum": "bell pepper|bell peppers|shimla mirch|शिमला मिर्च",
    "lemon": "lemons|nimbu|नींबू|नीम्बू",
    "banana": "bananas|kela|केला|केले",
    "apple": "apples|seb|सेब",
    "coconut": "nariyal|नारियल",
    "ginger": "adrak|अदरक",
    "garlic": "garlic cloves|garlic clove|cloves of garlic|clove of garlic|lahsun|lehsun|लहसुन",
    "ginger garlic paste": "ginger and garlic paste|adrak lahsun paste|अदरक लहसुन का पेस्ट",
    "salt": "namak|नमक",
    "sugar": "chini|cheeni|चीनी|शक्कर|shakkar",
    "jaggery": "gud|gur|गुड़|गुड",
    "water": "pani|paani|पानी",
    "oil": "tel|तेल",
    "ghee": "clarified butter|ghi|घी",
    "butter": "makkhan|makhan|मक्खन",
    "milk": "doodh|dudh|दूध",
    "coconut milk": "nariyal ka doodh|नारियल का दूध",
    "condensed milk": "कंडेंस्ड मिल्क",
    "yogurt": "yoghurt|curd|dahi|दही",
    "cream": "malai|मलाई",
    "mawa": "khoya|khoa|मावा|खोया",
    "dry fruits": "dry fruit|dried fruits|ड्राई फ्रूट|ड्राई फ्रूट्स|ड्राइ फ्रूट",
    "paneer": "पनीर",
    "cheese": "चीज़",
    "flour": "wheat flour|atta|aata|आटा|आटे",
    "gram flour": "chickpea flour|besan|बेसन",
    "rice flour": "chawal ka atta|चावल का आटा",
    "semolina": "sooji|suji|rava|सूजी|रवा",
    "rice": "chawal|chaawal|चावल",
    "lentil": "lentils|dal|daal|दाल|दालें",
    "chickpea": "chickpeas|chana|chole|चना|चने|छोले",
    "kidney bean": "kidney beans|rajma|राजमा",
    "dough": "गुंथा आटा|गुंधा आटा",
    "bread": "ब्रेड",
    "pasta": "पास्ता",
    "noodles": "noodle|नूडल्स",
    "egg": "eggs|anda|ande|अंडा|अंडे",
    "tofu": "टोफू",
    "chicken": "चिकन|मुर्गा",
    "fish": "machhli|machli|मछली",
    "cashew": "cashews|cashew nuts|cashew nut|kaju|kaaju|काजू",
    "almond": "almonds|badam|badaam|बादाम",
    "peanut": "peanuts|groundnuts|moongfali|मूंगफली|मूँगफली",
    "pistachio": "pistachios|pista|पिस्ता",
    "raisin": "raisins|kishmish|किशमिश",
    "saffron": "kesar|केसर",
    "bay leaf": "bay leaves|tej patta|tejpatta|तेज पत्ता|तेजपत्ता",
    "curry leaf": "curry leaves|kadi patta|कड़ी पत्ता|करी पत्ता",
    "fennel": "saunf|सौंफ",
    "fenugreek": "methi|मेथी",
    "asafoetida": "hing|heeng|हींग",
    "garam masala": "गरम मसाला|गर्म मसाला",
    "cardamom": "elaichi|ilaichi|elaichi powder|इलायची|इलाइची",
    "cumin": "jeera|jira|जीरा",
    "turmeric": "haldi|हल्दी",
    "coriander": "cilantro|dhania|dhaniya|धनिया",
    "chilli": "chili|chillies|chilies|mirch|मिर्च|मिर्ची",
    "black pepper": "kali mirch|काली मिर्च",
    "mustard seeds": "mustard seed|rai|राई|सरसों के दाने",
    "cinnamon": "dalchini|दालचीनी",
    "clove": "cloves|laung|लौंग",
    "tea": "chai|चाय",
    "chocolate": "चॉकलेट",
    "baking soda": "खाने का सोडा",
    "baking powder": "बेकिंग पाउडर",
}

_VERBS = {
    "taste": "tasting|चख|चखें|चखकर|chakho",
    "stir": "stirs|stirring|stirred|hilao|chalao|चलाओ|चलाते|हिलाएं|हिलाते",
    "saute": "sauté|sautéing|sauteing|bhuno|bhune|भूनो|भूनेंगे|भूनें|भूनकर",
    "pour": "pours|pouring|poured|add|adds|adding|added|daalo|dalo|daalenge|उंडेल",
    "sprinkle": "sprinkling|sprinkles|chhidko|chhidak",
    "knead": "kneading|kneads|gundho|goondho",
    "mix": "mixes|mixing|milao|milaao|milayenge|मिलाओ|मिलाएं|मिलाएँ|मिलाकर|मिलाते|मिलाएंगे|मिलायेंगे",
    "chop": "chops|chopping|cut|cuts|cutting|slice|slicing|dice|dicing|kaato|kato|kaat|kaatenge|katenge",
    "flip": "flipping|flips|palto|पलटो",
    "cover": "covers|covering|dhak|dhako|dhakenge|ढँक",
    "peel": "peeling|peels|chheel|cheel|chhil",
    "crush": "crushing|crushes|pound|pounding|koot|kut|कुट",
    "grind": "grinding|grinds|blend|blending|pees|peeso",
    "grate": "grating|grates|kaddukas|kaddukash|कद्दूकस|कदूकस",
    "boil": "boiling|boils|ubaal|ubalo|उबल|उबलते|उबलने",
    "cook": "cooking over heat|cooks|pakao|pakne|पकाओ|पकाएं|पकाएँ|पकाने|पकाते|पकने|पकाकर|पकाएंगे",
    "fry": "frying|fries|talo",
    "wash": "washing|rinse|rinsing|dhona|धो|धोकर|धोने",
    "soak": "soaking|bhigo|भिगो|भिगोकर",
    "strain": "straining|drain|draining|chhaan",
    "roll": "rolling|belo",
    "bake": "baking|बेक",
    "heat": "heating|गरम करें|गर्म करें|garam karo",
    "whisk": "whisking|beating|फेंट|फेंटें|फेंटकर",
}

# Expand only known consonant-final roots (e.g. काटेंगे, काटते, काटकर).
_ROOTS = {
    "chop": "काट", "saute": "भून", "pour": "डाल", "sprinkle": "छिड़क",
    "knead": "गूंध", "cover": "ढक", "peel": "छील", "crush": "कूट",
    "grind": "पीस", "boil": "उबाल", "fry": "तल", "strain": "छान", "roll": "बेल",
}
_TOOLS = {
    "pan": "pans|kadhai|kadai|karahi|कढ़ाई|कड़ाही|कढाई|पैन",
    "spoon": "spoons|chammach|चम्मच",
    "bowl": "bowls|कटोरा|कटोरी|katora|katori",
    "lid": "lids|dhakkan|ढक्कन",
    "mortar": "ओखली|okhli", "pestle": "मूसल|musal",
    "knife": "knives|chaku|चाकू",
    "pressure cooker": "प्रेशर कुकर|कुकर|cooker",
    "pot": "pots|पतीला|patila",
}
_STATES = {
    "brown": "browned|भूरा|भूरी|bhura",
    "chopped": "कटा|कटी|कटे|kata|sliced|diced",
    "soft": "नरम|मुलायम|naram",
    "grated": "कद्दूकस किया|कद्दूकस की|कद्दूकस किए",
    "thick": "thickened|गाढ़ा|गाढ़ी|gaadha",
    "golden": "सुनहरा|सुनहरी|sunehra",
    "raw": "uncooked|कच्चा|कच्ची|कच्चे|kaccha",
    "cooked": "पका हुआ|पकी हुई|पके हुए",
    "peeled": "छिला|छिली|छिले",
    "covered": "ढका|ढकी|ढके",
}
INGREDIENTS = frozenset(_FOODS)
ACTIONS = frozenset(_VERBS)
TOOLS = frozenset(_TOOLS)
STATES = frozenset(_STATES)
_NEGATION = {"no", "not", "without", "never", "don't", "dont", "नहीं", "नही", "बगैर", "न", "मत", "बिना", "nahi", "nahin", "mat", "bina"}


def tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    # Preserve script-specific vowel signs and accents. Dropping unknown
    # letters can turn a compound name into a false match on its last word.
    chars = []
    for i, char in enumerate(normalized):
        if char.isalpha() or unicodedata.category(char).startswith("M"):
            chars.append(char)
        elif char == "'" and i and normalized[i-1].isalpha() and normalized[i+1:i+2].isalpha():
            chars.append(char)
        else:
            chars.append(" ")
    return "".join(chars).split()


def _index() -> dict[tuple[str, ...], str]:
    index = {}
    for group in (_FOODS, _VERBS, _TOOLS, _STATES):
        for concept, variants in group.items():
            for alias in [concept, *variants.split("|")]:
                index[tuple(tokens(alias))] = concept
    for concept, root in _ROOTS.items():
        for suffix in ("", "ो", "ें", "ेँ", "ेँगे", "ेंगे", "ेंगी", "ता", "ती", "ते", "ना", "ने", "कर", "िए", "िये", "ूंगा", "ूंगी"):
            index[tuple(tokens(root + suffix))] = concept
    return index


_INDEX = _index()
_MAX_WORDS = max(map(len, _INDEX))


# For an action-only link the narration must not include an unknown target.
# Keep this narrower than the food lexicon. Unknown nouns must not become
# interchangeable simply because two instructions use the same verb.
_CONNECTORS = set("""
    a an the and it them now this that please in into with using well gently
    अब हम इसे इन्हें इसको इनको ये को में से और कर करिए लें लेते लेंगे हैं है
    करो करें लीजिए दीजिए फिर तक थोड़ा अच्छी तरह isko ise inko ab hum ko mein
    me se karo kar karein lo lenge hai hain
""".split())


def parse(text: str) -> tuple[set[str], bool]:
    words = tokens(text)
    found = set()
    unknown = False
    i = 0
    while i < len(words):
        for size in range(min(_MAX_WORDS, len(words) - i), 0, -1):
            key = tuple(words[i:i + size])
            if key in _INDEX:
                found.add(_INDEX[key])
                i += size
                break
        else:
            if words[i] not in _CONNECTORS:
                unknown = True
            i += 1
    return found, unknown


def concepts(text: str) -> set[str]:
    return parse(text)[0]


def negated(text: str) -> bool:
    return any(word in _NEGATION or word.endswith("n't") for word in tokens(text))


def object_labels(description: str) -> tuple[tuple[str, ...], ...]:
    """Read short, literal object names, optionally paired across scripts.

    These labels are scoped to one observation. Never extend the global index
    from a provider response or accept individual words from a longer phrase.
    """
    match = re.fullmatch(r"([^()\n]{1,60})(?:\s*\(([^()\n]{1,60})\))?", description.strip())
    if not match or negated(description):
        return ()
    labels = []
    for part in match.groups():
        if not part:
            continue
        words = tuple(tokens(part))
        if not 1 <= len(words) <= 4 or any(w in _CONNECTORS for w in words):
            return ()
        if any(char.isdigit() for char in part) or concepts(part) & (ACTIONS | STATES):
            return ()
        if len("".join(words)) >= 3 and not concepts(part):
            labels.append(words)
    return tuple(labels)


def mentions_label(words: list[str], labels: tuple[tuple[str, ...], ...]) -> bool:
    return any(tuple(words[i:i + len(label)]) == label
               for label in labels for i in range(len(words) - len(label) + 1))


def ingredient_names(label: str) -> set[str]:
    """Resolve whole names only. Keep unseen names local to the calling graph."""
    literal = " ".join(unicodedata.normalize("NFKC", label).casefold().split())
    words = tuple(tokens(literal))
    concept = _INDEX.get(words)
    if (concept not in INGREDIENTS or literal != " ".join(words)
            or (literal.endswith(" " + concept) and " " not in concept)):
        return {literal}
    # A generic name must not gain a more specific modifier via an alias.
    return {literal, concept} | {
        alias for alias in _FOODS[concept].split("|")
        if alias and not (alias.endswith(" " + concept) and " " not in concept)
    }

def food_mentions(text: str) -> list[tuple[str, str]]:
    """Return canonical keys and matching words, respecting multi-word aliases."""
    if negated(text):
        return []
    words = tokens(text)
    result = []
    i = 0
    while i < len(words):
        for size in range(min(_MAX_WORDS, len(words) - i), 0, -1):
            key = tuple(words[i:i + size])
            concept = _INDEX.get(key)
            if concept:
                if concept in INGREDIENTS:
                    result.append((concept, " ".join(key)))
                i += size
                break
        else:
            i += 1
    return result
