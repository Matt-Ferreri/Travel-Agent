
"""Budget validation for travel itineraries."""


def validate_budget(
    attractions,
    budget_usd,
    adults=1,
    children=0,
    transportation_usd=None,
    food_usd=None,
    accommodation_usd=None,
):
    """Calculate known trip expenses and compare against a budget."""

    if budget_usd is None or budget_usd < 0:
        raise ValueError("A non-negative budget is required.")

    if adults < 0 or children < 0:
        raise ValueError("Traveler counts cannot be negative.")

    expenses = {
        "transportation_usd": transportation_usd,
        "food_usd": food_usd,
        "accommodation_usd": accommodation_usd,
    }

    unknown_expenses = [
        name for name, value in expenses.items()
        if value is None
    ]

    if any(
        value is not None and value < 0
        for value in expenses.values()
    ):
        raise ValueError("Expenses cannot be negative.")

    transportation_usd = transportation_usd or 0
    food_usd = food_usd or 0
    accommodation_usd = accommodation_usd or 0

    attraction_costs = []
    missing_prices = []
    admission_total = 0

    for attraction in attractions:
        name = attraction.get("name", "Unknown attraction")
        price = attraction.get("estimated_cost_usd")

        if price is None:
            missing_prices.append(name)
            continue

        if price < 0:
            raise ValueError(f"Invalid price for {name}")

        # Adult admission price is the baseline.
        # Child prices must be provided separately.
        adult_total = price * adults

        child_price = attraction.get("child_cost_usd")

        if children > 0 and child_price is None:
            missing_prices.append(
                f"{name}: child admission price unknown"
            )
            child_total = 0
        else:
            child_total = (child_price or 0) * children

        total = adult_total + child_total
        admission_total += total

        attraction_costs.append({
            "name": name,
            "adult_total_usd": adult_total,
            "child_total_usd": child_total,
            "known_total_usd": total,
        })

    known_total = (
        admission_total
        + transportation_usd
        + food_usd
        + accommodation_usd
    )

    remaining = budget_usd - known_total
    complete = not missing_prices and not unknown_expenses

    if known_total > budget_usd:
        status = "over_budget"
    elif complete:
        status = "within_budget"
    else:
        status = "incomplete_estimate"

    return {
        "status": status,
        "budget_usd": budget_usd,
        "known_total_usd": round(known_total, 2),
        "remaining_usd": round(remaining, 2),
        "admission_total_usd": round(admission_total, 2),
        "transportation_usd": transportation_usd,
        "food_usd": food_usd,
        "accommodation_usd": accommodation_usd,
        "attraction_costs": attraction_costs,
        "missing_prices": missing_prices,
        "unknown_expenses": unknown_expenses,
        "estimate_complete": complete,
        "within_budget_confirmed": (
            complete and known_total <= budget_usd
        ),
    }
