from fogar_gateway.services.ha import model


def test_is_newer_naive_vs_aware_is_true():
    """Una marca sin zona frente a una con zona no se puede comparar: ante la duda, True."""
    assert model.is_newer("2026-11-30T10:00:00", "2026-11-30T09:00:00+00:00") is True
    assert model.is_newer("2026-11-30T08:00:00+00:00", "2026-11-30T09:00:00") is True


def test_is_newer_compares_aware():
    assert model.is_newer("2026-11-30T10:00:00+00:00", "2026-11-30T09:00:00+00:00") is True
    assert model.is_newer("2026-11-30T08:00:00+00:00", "2026-11-30T09:00:00+00:00") is False
