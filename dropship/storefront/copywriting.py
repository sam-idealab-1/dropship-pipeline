"""The words on a product's store page: name, tagline, description and feature bullets.

Two writers:
  claude    Claude writes the text from the product's facts. Needs the optional `anthropic` package
            (`pip install anthropic`) and an API key (ANTHROPIC_API_KEY or an `ant auth login` profile).
  template  Built from Alibaba's title alone. No setup, but plainer: expect to edit it.

If Claude isn't set up or its call fails, the template is used and the reason is returned.
"""
from __future__ import annotations

import json
import re

DEFAULT_MODEL = "claude-opus-5-5"
COPY_FIELDS = ("product_name", "tagline", "description", "features", "seo_title", "meta_description")
LIMITS = {"product_name": 60, "tagline": 120, "seo_title": 60, "meta_description": 155, "feature": 90}

# Words in supplier titles that mean something to wholesale buyers but not to shoppers.
_NOISE = [
    r"\b\d+\s?(?:pc|pcs|piece|pieces|set|sets)\b",
    r"\b(?:usa|us)\s+local\s+stock\b", r"\bstock\s+in\s+(?:the\s+)?(?:usa|us)\b", r"\bin\s+stock\b",
    r"\bfree\s+shipping\b", r"\bdrop\s?shipping\b", r"\bwholesale\b", r"\bfactory(?:\s+direct)?\b",
    r"\bhot\s+(?:sale|selling)\b", r"\bbest\s+(?:selling|seller|price)\b", r"\bnew\s+arrivals?\b",
    r"\bhigh\s+quality\b", r"\bcustom(?:ized)?\s+logo\b", r"\boem\b", r"\bodm\b", r"\b20\d\d\b", r"\bnew\b",
]
_SMALL_WORDS = {"a", "an", "and", "as", "at", "for", "in", "of", "on", "or", "the", "to", "with"}
# Audience and hype words that make a product name long without saying what it is.
_NAME_FILLER = set("men women mens womens men's women's unisex ladies girls boys kids luxury fashion fashionable "
                   "classic trendy sweet cool style statement popular cute".split())

SYSTEM_PROMPT = """You write the text for a one-product online store page.

Rules:
- Use only facts stated in the supplier's title and the facts list. Never invent materials, sizes, \
certifications, warranties, ratings, reviews or delivery times.
- Don't mention Alibaba, suppliers, wholesale or dropshipping.
- Don't name brands or trademarks, except to say what a part fits (e.g. "fits Toyota").
- No fake urgency or scarcity, no "best in the world" claims, no health or safety claims.
- Plain, warm American English that a shopper would trust. Short sentences.

Fields:
- product_name: a clean product name for the page heading, at most 60 characters.
- tagline: one sentence, at most 120 characters, saying why someone would want it.
- description: 2 short paragraphs.
- features: 3 to 6 bullet points, each at most 90 characters.
- seo_title: at most 60 characters.
- meta_description: at most 155 characters."""

_SCHEMA = {
    "type": "object",
    "properties": {
        "product_name": {"type": "string"},
        "tagline": {"type": "string"},
        "description": {"type": "array", "items": {"type": "string"}},
        "features": {"type": "array", "items": {"type": "string"}},
        "seo_title": {"type": "string"},
        "meta_description": {"type": "string"},
    },
    "required": list(COPY_FIELDS),
    "additionalProperties": False,
}


class CopyError(RuntimeError):
    """Claude couldn't write the text; the reason says why."""


# --- template ---------------------------------------------------------------
def clean_title(title: str) -> str:
    text = title or ""
    for pattern in _NOISE:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" ,-/|")
    return re.sub(r"\s+,", ",", text)


def _title_case(text: str) -> str:
    words = text.split()
    out = []
    for i, w in enumerate(words):
        if any(c.isdigit() for c in w) or (w.isupper() and len(w) > 1):
            out.append(w)  # keep "61", "LED", "18K" as they are
        elif i and w.lower() in _SMALL_WORDS:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[: limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut or text[:limit]


def _short_name(words: list[str], limit: int) -> str:
    """Fit a name in `limit` characters, keeping its last two words, which usually say what it is.

    "18K Gold Plated Sterling Silver VVS Moissanite Diamond Stud Earrings" (68 characters)
    -> "18K Gold Plated Sterling Silver VVS Moissanite Stud Earrings"
    """
    if len(" ".join(words)) <= limit or len(words) <= 3:
        return _clip(" ".join(words), limit)
    tail = words[-2:]
    front = []
    for w in words[:-2]:
        if len(" ".join(front + [w] + tail)) > limit:
            break
        front.append(w)
    return " ".join(front + tail) if front else _clip(" ".join(words), limit)


def template_copy(product: dict) -> dict:
    """Page text built from Alibaba's title, for when Claude isn't available."""
    cleaned = clean_title(product.get("title") or "") or "Product"
    # "61 Key Digital Piano Keyboard with 200 Tones, 200 Rhythms, ..." -> name + feature list
    first, *other_parts = [part.strip() for part in cleaned.split(",")]
    head, *with_part = re.split(r"\s+with\s+", first, maxsplit=1, flags=re.IGNORECASE)
    name_words = [w for w in head.split() if w.lower().strip("'") not in _NAME_FILLER] or head.split()
    name = _title_case(_short_name(name_words, LIMITS["product_name"]))
    features = []
    for part in with_part + other_parts:
        for piece in re.split(r"\s+and\s+", part, flags=re.IGNORECASE):
            if piece.strip() and piece.strip().lower() != name.lower():
                features.append(_clip(_title_case(piece.strip()), LIMITS["feature"]))
    features = features[:6]

    description = [f"{name}{' with ' + ', '.join(f.lower() for f in features[:4]) if features else ''}."]
    extras = []
    if product.get("free_shipping"):
        extras.append("Shipping is free")
    if product.get("ships_in_48h"):
        extras.append("orders are dispatched within 48 hours")
    if extras:
        description.append((", and ".join(extras) + ".").capitalize())
    return {
        "product_name": name,
        "tagline": _clip(cleaned[:1].upper() + cleaned[1:], LIMITS["tagline"]),
        "description": description,
        "features": features,
        "seo_title": _clip(name, LIMITS["seo_title"]),
        "meta_description": _clip(" ".join(description), LIMITS["meta_description"]),
    }


# --- Claude -----------------------------------------------------------------
def _facts(product: dict, price: float) -> str:
    lines = [f"Supplier's title: {product.get('title') or ''}", f"Our price: ${price:.2f}"]
    if product.get("free_shipping"):
        lines.append("Free shipping")
    if product.get("ships_in_48h"):
        lines.append("Dispatched within 48 hours of the order")
    if product.get("rating"):
        lines.append(f"Supplier rating: {product['rating']:g} out of 5 (don't quote it as a customer review)")
    return "\n".join(lines)


def _validate(data) -> dict:
    if not isinstance(data, dict):
        raise CopyError("Claude's answer wasn't a JSON object")
    missing = [f for f in COPY_FIELDS if not data.get(f)]
    if missing:
        raise CopyError(f"Claude's answer is missing {', '.join(missing)}")
    paragraphs = data["description"] if isinstance(data["description"], list) else [data["description"]]
    features = data["features"] if isinstance(data["features"], list) else [data["features"]]
    return {
        "product_name": _clip(str(data["product_name"]), LIMITS["product_name"]),
        "tagline": _clip(str(data["tagline"]), LIMITS["tagline"]),
        "description": [str(p).strip() for p in paragraphs if str(p).strip()][:4],
        "features": [_clip(str(f), LIMITS["feature"]) for f in features if str(f).strip()][:6],
        "seo_title": _clip(str(data["seo_title"]), LIMITS["seo_title"]),
        "meta_description": _clip(str(data["meta_description"]), LIMITS["meta_description"]),
    }


def claude_copy(product: dict, price: float, *, model: str = DEFAULT_MODEL, client=None) -> dict:
    """Ask Claude for the page text. Raises CopyError with a readable reason if it can't."""
    if client is None:
        try:
            import anthropic
        except ImportError:
            raise CopyError("the `anthropic` package isn't installed (pip install anthropic)") from None
        client = anthropic.Anthropic()  # key from ANTHROPIC_API_KEY or an `ant auth login` profile
    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": _facts(product, price)}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _SCHEMA}},
            # If a safety check declines the request, the API retries it on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except Exception as e:  # missing key, network, rate limit, API error: report and fall back
        raise CopyError(_describe_api_error(e)) from None
    if response.stop_reason == "refusal":
        raise CopyError("Claude declined to write this page")
    if response.stop_reason == "max_tokens":
        raise CopyError("Claude's answer was cut off")
    text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "")
    try:
        return _validate(json.loads(text))
    except json.JSONDecodeError:
        raise CopyError("Claude's answer wasn't valid JSON") from None


def _describe_api_error(e: Exception) -> str:
    try:
        import anthropic
    except ImportError:
        return f"{type(e).__name__}: {e}"
    if isinstance(e, anthropic.AuthenticationError):
        return "the Anthropic API key is missing or invalid"
    if isinstance(e, anthropic.RateLimitError):
        return "Claude's rate limit was hit; try again in a minute"
    if isinstance(e, anthropic.APIStatusError):
        return f"Claude API error {e.status_code}: {e.message}"
    if isinstance(e, anthropic.APIConnectionError):
        return "couldn't reach the Claude API (network)"
    if "auth" in str(e).lower() or "api_key" in str(e).lower():
        return "no Anthropic API key found (set ANTHROPIC_API_KEY or run `ant auth login`)"
    return f"{type(e).__name__}: {e}"


def write_copy(product: dict, price: float, writer: str = "claude", *, model: str = DEFAULT_MODEL,
               client=None) -> tuple[dict, str, str | None]:
    """Returns (copy, source, note). source is "claude" or "template"; note explains a fallback."""
    if writer == "claude":
        try:
            return claude_copy(product, price, model=model, client=client), "claude", None
        except CopyError as e:
            return template_copy(product), "template", f"Claude didn't write the text: {e}. Used the template."
    return template_copy(product), "template", None
