"""Pure helpers for idempotent delivery state transitions."""


def claim_terminal_delivery_outcome(outcomes, delivery_id, outcome):
    """Regista o único resultado terminal de uma entrega.

    Uma entrega só pode acabar num estado terminal: ``completed`` ou ``failed``.
    Mensagens repetidas ou contraditórias são rejeitadas sem alterar o registo.

    Args:
        outcomes (dict[str, str]): Resultado terminal já registado de cada entrega.
        delivery_id (str): Identificador da entrega.
        outcome (str): Resultado terminal proposto: ``completed`` ou ``failed``.

    Returns:
        tuple[bool, str | None]: ``(aceite, resultado_anterior)``: se este resultado foi
            registado e qual já lá estava, se houver.

    Raises:
        ValueError: Se ``outcome`` não for um resultado terminal válido.
    """
    if not delivery_id:
        return False, None
    previous = outcomes.get(delivery_id)
    if previous is not None:
        return False, previous
    if outcome not in {"completed", "failed"}:
        raise ValueError(f"Invalid terminal delivery outcome: {outcome}")
    outcomes[delivery_id] = outcome
    return True, None
