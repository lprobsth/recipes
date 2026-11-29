"""Food availability for a household: "on hand", "in stock" and substitutes.

Two kinds of availability are kept apart:

- **on hand** (``Food.onhand_users``): the food is always there, no amount is tracked.
- **in stock** (``InventoryEntry``): the household has an amount > 0 of the food in one of its inventory locations.

Substitute rules are read from the needed food ("who may replace me?"), see ``substitute_available_q``.
"""
from django.db.models import BooleanField, Case, Exists, OuterRef, Q, Value, When
from django.db.models.functions import Substr

from cookbook.helper.permission_helper import get_household_user_ids
from cookbook.models import Food


def onhand_q(shopping_users):
    """Food is marked on hand by one of ``shopping_users``."""
    return Q(onhand_users__in=shopping_users)


def in_stock_q(household):
    """Food has an amount > 0 in one of the household's inventory locations (never true without a household)."""
    if household is None:
        return Q(pk__in=[])
    return Q(inventoryentry__amount__gt=0, inventoryentry__inventory_location__household=household)


def substitute_available_q(available):
    """Q for foods that have at least one substitute contained in ``available`` (a Food queryset).

    Candidates for food X:
    - explicit ``X.substitute`` rows, in the direction they are stored
    - all descendants of X if ``X.substitute_children``
    - all other foods with the same parent if ``X.substitute_siblings``

    Tree rules are not used for root foods without children. Root foods with children treat all other root
    foods as siblings. Substitutes are not chained: a candidate must itself be in ``available``.
    """
    explicit = Exists(Food.substitute.through.objects.filter(from_food=OuterRef('pk'), to_food__in=available))
    children = Exists(available.filter(path__startswith=OuterRef('path'), depth__gt=OuterRef('depth')))
    siblings = Exists(
        available.filter(
            path__startswith=Substr(OuterRef('path'), 1, Food.steplen * (OuterRef('depth') - 1)),
            depth=OuterRef('depth'),
        ).exclude(pk=OuterRef('pk'))
    )
    uses_tree = ~Q(depth=1, numchild=0)
    return (
        Q(explicit)
        | (uses_tree & Q(substitute_children=True) & Q(children))
        | (uses_tree & Q(substitute_siblings=True) & Q(siblings))
    )


AVAILABILITY_FIELDS = ('availability_onhand', 'availability_in_stock', 'availability_substitute_onhand', 'availability_substitute_in_stock')


def _as_bool(q):
    return Case(When(q, then=Value(True)), default=Value(False), output_field=BooleanField())


def annotate_availability(queryset, user_space):
    """Annotate a Food queryset with the four ``AVAILABILITY_FIELDS`` for the household of ``user_space``.

    Without a user space (e.g. share links) every field is False.
    """
    shopping_users = get_household_user_ids(user_space)
    if not shopping_users:
        return queryset.annotate(**{f: Value(False, output_field=BooleanField()) for f in AVAILABILITY_FIELDS})

    household = getattr(user_space, 'household', None)
    onhand = Food.objects.filter(onhand_q(shopping_users))
    in_stock = Food.objects.filter(in_stock_q(household))
    return queryset.annotate(
        availability_onhand=Exists(onhand.filter(pk=OuterRef('pk'))),
        availability_in_stock=Exists(in_stock.filter(pk=OuterRef('pk'))),
        availability_substitute_onhand=_as_bool(substitute_available_q(onhand)),
        availability_substitute_in_stock=_as_bool(substitute_available_q(in_stock)),
    )


def get_availability(food, user_space):
    """Availability of a single food as a dict. Uses annotations when present, otherwise one query (cached on the object)."""
    if not all(hasattr(food, f) for f in AVAILABILITY_FIELDS):
        values = annotate_availability(Food.objects.filter(pk=food.pk), user_space).values(*AVAILABILITY_FIELDS).first() or {}
        for f in AVAILABILITY_FIELDS:
            setattr(food, f, bool(values.get(f, False)))
    return {f: getattr(food, f) for f in AVAILABILITY_FIELDS}


def clear_availability(food):
    """Drop cached availability values, e.g. after ``onhand_users`` or substitutes changed."""
    for f in AVAILABILITY_FIELDS:
        food.__dict__.pop(f, None)


SUBSTITUTE_RULES = ('explicit', 'children', 'siblings')


def _uses_tree(food):
    return not (food.depth == 1 and food.numchild == 0)


def _sibling_prefix(food):
    return food.path[:Food.steplen * (food.depth - 1)]


def substitute_candidates_q(food):
    """Q for the foods that may replace ``food``; the same rules as ``substitute_available_q``, for a single food."""
    q = Q(pk__in=Food.substitute.through.objects.filter(from_food=food).values('to_food'))
    if _uses_tree(food) and food.substitute_children:
        q |= Q(path__startswith=food.path, depth__gt=food.depth)
    if _uses_tree(food) and food.substitute_siblings:
        q |= Q(path__startswith=_sibling_prefix(food), depth=food.depth) & ~Q(pk=food.pk)
    return q


def substitute_rules(food, candidate, explicit_ids):
    """Which rules make ``candidate`` a substitute for ``food`` (subset of ``SUBSTITUTE_RULES``)."""
    rules = []
    if candidate.pk in explicit_ids:
        rules.append('explicit')
    if _uses_tree(food) and food.substitute_children and candidate.path.startswith(food.path) and candidate.depth > food.depth:
        rules.append('children')
    if (_uses_tree(food) and food.substitute_siblings and candidate.pk != food.pk
            and candidate.path.startswith(_sibling_prefix(food)) and candidate.depth == food.depth):
        rules.append('siblings')
    return rules
