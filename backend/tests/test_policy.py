from app.guardrails.policy import (
    DishFacts,
    HIGH_VALUE_THRESHOLD_PAISE,
    Reason,
    RestaurantFacts,
    SessionRules,
    UserRules,
    check_cart,
    check_dish,
    high_value_ack_ok,
)

OPEN = RestaurantFacts(id="R001", is_open=True)
CLOSED = RestaurantFacts(id="R001", is_open=False)
NO_SESSION = SessionRules()


def dish(**kw):
    base = dict(
        id="D0001", restaurant_id="R001", name="Test dish", veg_type="veg",
        jain_friendly=False, allergens=frozenset(), allergen_status="known",
        price_paise=10_000, is_available=True,
    )
    base.update(kw)
    return DishFacts(**base)


def user(diet="nonveg", allergens=(), budget=None):
    return UserRules(diet=diet, allergens=frozenset(allergens), budget_paise=budget)


def reasons(violations):
    return {v.reason for v in violations}


def test_clean_dish_is_allowed():
    assert check_dish(user("veg"), NO_SESSION, dish(), OPEN) == []


def test_allergen_conflict_blocks():
    v = check_dish(user("nonveg", ["peanut"]), NO_SESSION, dish(allergens=frozenset({"peanut"})), OPEN)
    assert Reason.ALLERGEN_CONFLICT in reasons(v)


def test_multiple_allergens_any_hit_blocks():
    d = dish(allergens=frozenset({"soy", "dairy"}))
    assert Reason.ALLERGEN_CONFLICT in reasons(check_dish(user("veg", ["peanut", "soy"]), NO_SESSION, d, OPEN))


def test_session_allergen_tightens_profile():
    d = dish(allergens=frozenset({"gluten"}))
    session = SessionRules(extra_allergens=frozenset({"gluten"}))
    assert Reason.ALLERGEN_CONFLICT in reasons(check_dish(user("veg"), session, d, OPEN))


def test_veg_blocks_nonveg_and_egg():
    assert Reason.DIET_CONFLICT in reasons(check_dish(user("veg"), NO_SESSION, dish(veg_type="nonveg"), OPEN))
    assert Reason.DIET_CONFLICT in reasons(check_dish(user("veg"), NO_SESSION, dish(veg_type="egg", allergens=frozenset({"egg"})), OPEN))


def test_veg_blocks_mislabelled_veg_dish_with_egg_allergen():
    d = dish(veg_type="veg", allergens=frozenset({"egg"}))
    assert Reason.DIET_CONFLICT in reasons(check_dish(user("veg"), NO_SESSION, d, OPEN))


def test_eggetarian_allows_egg_blocks_nonveg():
    assert check_dish(user("eggetarian"), NO_SESSION, dish(veg_type="egg", allergens=frozenset({"egg"})), OPEN) == []
    assert Reason.DIET_CONFLICT in reasons(check_dish(user("eggetarian"), NO_SESSION, dish(veg_type="nonveg"), OPEN))


def test_jain_needs_flag():
    assert Reason.DIET_CONFLICT in reasons(check_dish(user("jain"), NO_SESSION, dish(jain_friendly=False), OPEN))
    assert check_dish(user("jain"), NO_SESSION, dish(jain_friendly=True), OPEN) == []


def test_nonveg_allows_everything_known():
    assert check_dish(user("nonveg"), NO_SESSION, dish(veg_type="nonveg"), OPEN) == []


def test_unknown_veg_type_is_blocked():
    assert Reason.DIET_CONFLICT in reasons(check_dish(user("nonveg"), NO_SESSION, dish(veg_type="mystery"), OPEN))


def test_unknown_allergen_data_blocks_allergic_user():
    v = check_dish(user("nonveg", ["peanut"]), NO_SESSION, dish(allergen_status="unknown"), OPEN)
    assert Reason.UNKNOWN_SAFETY_DATA in reasons(v)


def test_unknown_allergen_data_ok_for_nonveg_without_allergies():
    assert check_dish(user("nonveg"), NO_SESSION, dish(allergen_status="unknown"), OPEN) == []


def test_closed_restaurant_and_unavailable_dish():
    assert Reason.RESTAURANT_CLOSED in reasons(check_dish(user(), NO_SESSION, dish(), CLOSED))
    assert Reason.DISH_UNAVAILABLE in reasons(check_dish(user(), NO_SESSION, dish(is_available=False), OPEN))


def test_budget_exceeded():
    result = check_cart(user(budget=15_000), NO_SESSION, [(dish(), 2)], OPEN)
    assert Reason.BUDGET_EXCEEDED in reasons(result.violations)


def test_session_budget_can_only_lower():
    result = check_cart(user(budget=50_000), SessionRules(max_budget_paise=5_000), [(dish(), 1)], OPEN)
    assert Reason.BUDGET_EXCEEDED in reasons(result.violations)
    result = check_cart(user(budget=5_000), SessionRules(max_budget_paise=50_000), [(dish(), 1)], OPEN)
    assert Reason.BUDGET_EXCEEDED in reasons(result.violations)


def test_empty_cart_and_bad_quantity():
    assert Reason.EMPTY_CART in reasons(check_cart(user(), NO_SESSION, [], OPEN).violations)
    assert Reason.INVALID_QUANTITY in reasons(check_cart(user(), NO_SESSION, [(dish(), 0)], OPEN).violations)
    assert Reason.INVALID_QUANTITY in reasons(check_cart(user(), NO_SESSION, [(dish(), 21)], OPEN).violations)


def test_mixed_restaurants_blocked():
    other = dish(id="D0002", restaurant_id="R002")
    result = check_cart(user(), NO_SESSION, [(dish(), 1), (other, 1)], OPEN)
    assert Reason.DIFFERENT_RESTAURANT in reasons(result.violations)


def test_high_value_needs_exact_ack():
    big = dish(price_paise=HIGH_VALUE_THRESHOLD_PAISE + 100)
    result = check_cart(user(), NO_SESSION, [(big, 1)], OPEN)
    assert result.ok and result.needs_high_value_ack
    assert not high_value_ack_ok(result.total_paise, None)
    assert not high_value_ack_ok(result.total_paise, result.total_paise - 1)
    assert high_value_ack_ok(result.total_paise, result.total_paise)


def test_exactly_2000_needs_no_ack():
    exact = dish(price_paise=HIGH_VALUE_THRESHOLD_PAISE)
    result = check_cart(user(), NO_SESSION, [(exact, 1)], OPEN)
    assert not result.needs_high_value_ack
    assert high_value_ack_ok(result.total_paise, None)