"""Count what each model call costs, and refuse a call once the day's limit is reached."""

from types import SimpleNamespace

# USD for a million tokens: input, output. As of 2026-12-10.
PRICES = {
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-opus-5-6": (4.00, 20.00),
}
CACHE_WRITE = 1.25
PER = 1_000_000


class OverLimit(Exception):
    """The day's limit is reached: the call was not made."""


class NoPrice(Exception):
    """The model is not in the price table, so its calls cannot be counted."""


class NoUsage(Exception):
    """A reply came without its token counts, so its cost cannot be counted."""


def _field(obj, name: str):
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _get(obj, name: str) -> int:
    """An optional count (cache tokens): absent means zero."""
    return _field(obj, name) or 0


def _need(obj, name: str) -> int:
    """A count every reply must carry: absent is an error, never a free call."""
    if obj is None:
        raise NoUsage("the reply has no usage, so its cost cannot be counted")
    value = _field(obj, name)
    if value is None:
        raise NoUsage(f"the reply's usage has no {name}, so its cost cannot be counted")
    return value


def _price(model: str) -> tuple[float, float]:
    try:
        return PRICES[model]
    except KeyError:
        raise NoPrice(f"no price for model {model}") from None


def cost_usd(model: str, usage) -> float:
    """The dollars one reply cost. Cache reads are counted at the full input price."""
    price_in, price_out = _price(model)
    plain = _need(usage, "input_tokens") + _get(usage, "cache_read_input_tokens")
    written = _get(usage, "cache_creation_input_tokens")
    out = _need(usage, "output_tokens")
    return (plain * price_in + written * price_in * CACHE_WRITE + out * price_out) / PER


class Metered:
    """A client whose messages.create counts every reply and refuses past the limit."""

    def __init__(self, client, record, allowed):
        self._client = client
        self._record = record
        self._allowed = allowed
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request):
        if not self._allowed():
            raise OverLimit("the day's limit for model calls is reached")
        model = request.get("model")
        _price(model)
        reply = self._client.messages.create(**request)
        usage = _field(reply, "usage")
        usd = cost_usd(model, usage)
        self._record(model, _need(usage, "input_tokens"), _need(usage, "output_tokens"), usd)
        return reply
