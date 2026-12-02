"""Budget validation for travel itineraries."""


def _price_verified(attraction: dict) -> bool:
    """True only when admission was explicitly marked verified."""
    if attraction.get("price_verified") is True:
        return True
    verification = attraction.get("verification") or {}
    if isinstance(verification, dict) and verification.get("price_verified") is True:
        return True
    source = str(attraction.get("price_source") or "").strip().lower()
    return source in {"verified", "official", "live_scrape"}


def _price_status(attraction: dict) -> str:
    """Classify admission as verified, estimate_unverified, or unknown."""
    price = attraction.get("estimated_cost_usd")
    if price is None:
        return "unknown"
    if _price_verified(attraction):
        return "verified"
    return "estimate_unverified"


def format_price_label(attraction: dict) -> str:
    """Human-readable per-stop price label for answers / UI."""
    name = attraction.get("name", "Unknown attraction")
    status = _price_status(attraction)
    price = attraction.get("estimated_cost_usd")
    if status == "verified":
        return f"{name}: price verified ${price}"
    if status == "estimate_unverified":
        return f"{name}: price estimate (unverified) ${price}"
    return f"{name}: price unknown"


def validate_budget(
    attractions,
    budget_usd,
    adults=1,
    children=0,
    transportation_usd=None,
    food_usd=None,
    accommodation_usd=None,
):
    """Calculate known trip expenses and compare against a budget.

    Admission is only treated as confirmed when price_verified is true.
    Numeric fixture/unverified estimates may still be summed for planning,
    but they keep the estimate incomplete and block within_budget_confirmed.
    """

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
    unverified_prices = []
    price_labels = []
    admission_total = 0
    verified_admission_total = 0

    for attraction in attractions:
        name = attraction.get("name", "Unknown attraction")
        price = attraction.get("estimated_cost_usd")
        status = _price_status(attraction)
        label = format_price_label(attraction)
        price_labels.append(label)

        if price is None:
            missing_prices.append(name)
            attraction_costs.append({
                "name": name,
                "price_status": status,
                "price_label": label,
                "adult_total_usd": None,
                "child_total_usd": None,
                "known_total_usd": None,
                "price_verified": False,
            })
            continue

        if price < 0:
            raise ValueError(f"Invalid price for {name}")

        if status == "estimate_unverified":
            unverified_prices.append(name)

        # Adult admission price is the baseline.
        # Child prices must be provided separately.
        adult_total = price * adults

        child_price = attraction.get("child_cost_usd")
        child_verified = (
            attraction.get("child_price_verified") is True
            or status == "verified"
        )

        if children > 0 and child_price is None:
            missing_prices.append(
                f"{name}: child admission price unknown"
            )
            child_total = 0
        else:
            child_total = (child_price or 0) * children
            if (
                children > 0
                and child_price is not None
                and not child_verified
                and name not in unverified_prices
            ):
                unverified_prices.append(
                    f"{name}: child admission estimate unverified"
                )

        total = adult_total + child_total
        admission_total += total
        if status == "verified" and (
            children == 0 or child_price is not None
        ):
            # Only count toward verified admission when adult price is
            # verified and any needed child price is present.
            if children == 0 or child_verified:
                verified_admission_total += total

        attraction_costs.append({
            "name": name,
            "price_status": status,
            "price_label": label,
            "adult_total_usd": adult_total,
            "child_total_usd": child_total,
            "known_total_usd": total,
            "price_verified": status == "verified",
        })

    known_total = (
        admission_total
        + transportation_usd
        + food_usd
        + accommodation_usd
    )
    verified_known_total = (
        verified_admission_total
        + transportation_usd
        + food_usd
        + accommodation_usd
    )

    remaining = budget_usd - known_total
    prices_complete = not missing_prices and not unverified_prices
    complete = prices_complete and not unknown_expenses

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
        "verified_known_total_usd": round(verified_known_total, 2),
        "remaining_usd": round(remaining, 2),
        "admission_total_usd": round(admission_total, 2),
        "verified_admission_total_usd": round(verified_admission_total, 2),
        "transportation_usd": transportation_usd,
        "food_usd": food_usd,
        "accommodation_usd": accommodation_usd,
        "attraction_costs": attraction_costs,
        "price_labels": price_labels,
        "missing_prices": missing_prices,
        "unverified_prices": unverified_prices,
        "unknown_expenses": unknown_expenses,
        "estimate_complete": complete,
        "within_budget_confirmed": (
            complete and known_total <= budget_usd
        ),
        "note": (
            "Affordability is confirmed only when every selected admission "
            "is price_verified and food/transport/lodging are known. "
            "Unverified or missing prices keep status incomplete_estimate."
        ),
    }
