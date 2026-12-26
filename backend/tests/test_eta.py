import pytest

from app.eta import (
    DEFAULT_DISTANCE_KM,
    eta_for_cart,
    eta_minutes,
    haversine_km,
    travel_minutes,
)


def test_haversine_same_point_is_zero():
    assert haversine_km(12.97, 77.59, 12.97, 77.59) == pytest.approx(0.0, abs=1e-9)


def test_one_degree_latitude_is_about_111_km():
    assert haversine_km(12.0, 77.0, 13.0, 77.0) == pytest.approx(111.2, abs=0.5)


def test_travel_minutes_rounds_up():
    assert travel_minutes(0) == 0
    assert travel_minutes(3.0) == 12  # 3 * 1.3 / 20 * 60 = 11.7


def test_negative_distance_rejected():
    with pytest.raises(ValueError):
        travel_minutes(-1)


def test_eta_adds_prep_and_travel():
    assert eta_minutes(20, 3.0) == 32


def test_missing_address_uses_default_distance():
    assert eta_minutes(20, None) == eta_minutes(20, DEFAULT_DISTANCE_KM)


def test_cart_eta_uses_slowest_dish():
    assert eta_for_cart([10, 25, 15], 3.0) == eta_minutes(25, 3.0)


def test_empty_cart_rejected():
    with pytest.raises(ValueError):
        eta_for_cart([], 3.0)