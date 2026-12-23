"""Every model client is built here."""


def make(api_key: str):
    import anthropic

    return anthropic.Anthropic(api_key=api_key)
