"""Is there enough? Amount-aware availability of a recipe's ingredients for one household.

Each recipe is checked on its own (stock is not shared between recipes, see roadmap item 1b).
Rules and statuses: planning concept "on hand and in stock" / plan 01a.

Status per ingredient, first match wins:
- ``enough``: food on hand, or own stock covers the needed amount
- ``substitute``: a substitute is on hand, or one substitute's stock covers the needed amount
- ``combined``: own stock and substitutes' stock together cover it (only shown, nothing is chosen)
- ``partial``: some stock, but not enough (``missing_amount`` says how much is missing)
- ``unknown``: there is stock, but it can't be converted into the ingredient's unit
- ``missing``: nothing
Headers, ingredients without food and foods set to "ignore shopping" are not counted.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.db.models import F, Prefetch

from cookbook.helper.food_availability_helper import in_stock_q, onhand_q, substitute_rules
from cookbook.helper.permission_helper import get_household_user_ids
from cookbook.helper.unit_conversion_helper import UnitConversionHelper
from cookbook.models import Food, Ingredient, InventoryEntry, Recipe, Step, UnitConversion

ENOUGH = 'enough'
SUBSTITUTE = 'substitute'
COMBINED = 'combined'
PARTIAL = 'partial'
UNKNOWN = 'unknown'
MISSING = 'missing'
STATUSES = (ENOUGH, SUBSTITUTE, COMBINED, PARTIAL, UNKNOWN, MISSING)
AVAILABLE_STATUSES = (ENOUGH, SUBSTITUTE, COMBINED)

# conversions are not exact (rounding of custom conversions), so 499.99 g count as 500 g
TOLERANCE = Decimal('0.005')
PRECISION = Decimal('0.000001')


def _covers(amount, needed):
    return amount >= needed * (1 - TOLERANCE)


class _Stock:
    """Stock entries of one food, converted lazily into the units asked for."""

    def __init__(self, food, entries, conversion_helper):
        self.food = food
        self.entries = entries
        self._uch = conversion_helper
        self._converted = {}  # entry id -> {unit id or None: amount}

    @property
    def expired(self):
        today = date.today()
        return any(e.expires is not None and e.expires < today for e in self.entries)

    def _conversions(self, entry):
        if entry.id not in self._converted:
            if entry.unit is None:
                self._converted[entry.id] = {None: entry.amount}
            else:
                pseudo = Ingredient(amount=entry.amount, unit=entry.unit, food=self.food, space=self.food.space)
                amounts = {}
                for c in self._uch.get_conversions(pseudo):
                    if c.unit is not None and c.unit.id not in amounts:
                        # base unit conversions go through float division (0.6 kg -> 599.99999 g), round that away
                        amounts[c.unit.id] = Decimal(c.amount).quantize(PRECISION)
                self._converted[entry.id] = amounts
        return self._converted[entry.id]

    def amount_in(self, unit):
        """(converted amount, True if some entries could not be converted) for the given unit (None = no unit)."""
        unit_id = unit.id if unit is not None else None
        total = Decimal(0)
        unconvertible = False
        for e in self.entries:
            conversions = self._conversions(e)
            if unit_id in conversions:
                total += conversions[unit_id]
            else:
                unconvertible = True
        return total, unconvertible


class RecipeAvailability:
    """Checks recipes against the stock and "on hand" flags of the household of ``user_space``."""

    def __init__(self, user_space):
        self.user_space = user_space
        self.space = getattr(user_space, 'space', None)
        self.household = getattr(user_space, 'household', None)
        self.shopping_users = get_household_user_ids(user_space)
        self._loaded = False

    # ------------------------------------------------------------------ loading

    def _load_household(self):
        """On hand foods, stocked foods with their entries; independent of the recipes, loaded once."""
        if self._loaded:
            return
        self._loaded = True
        self.onhand_ids = set()
        self.stock = {}
        self.available = []
        if not self.shopping_users:
            return

        self.onhand_ids = set(Food.objects.filter(onhand_q(self.shopping_users)).values_list('id', flat=True))
        conversions = UnitConversion.objects.select_related('base_unit', 'converted_unit', 'food')
        entries = InventoryEntry.objects.none()
        if self.household is not None:
            entries = InventoryEntry.objects.filter(
                amount__gt=0, inventory_location__household=self.household, space=self.space, food__isnull=False,
            ).select_related('unit', 'food', 'food__space').prefetch_related(
                Prefetch('unit__unit_conversion_base_relation', queryset=conversions),
                Prefetch('unit__unit_conversion_converted_relation', queryset=conversions),
            )
        by_food = defaultdict(list)
        foods = {}
        for e in entries:
            by_food[e.food_id].append(e)
            foods[e.food_id] = e.food
        uch = UnitConversionHelper(self.space)
        self.stock = {fid: _Stock(foods[fid], es, uch) for fid, es in by_food.items()}

        # foods that can matter as substitutes: on hand or in stock (path/depth needed for the tree rules)
        self.available = list(Food.objects.filter(onhand_q(self.shopping_users) | in_stock_q(self.household)).distinct())

    def _ingredients(self, recipe_ids):
        """Ingredients per recipe id, including those of sub-recipe steps (one level, like the recipe view)."""
        sub_recipes = defaultdict(set)
        for recipe_id, sub_id in Step.objects.filter(recipe__in=recipe_ids, step_recipe__isnull=False).values_list('recipe', 'step_recipe'):
            sub_recipes[recipe_id].add(sub_id)
        all_ids = set(recipe_ids) | {s for subs in sub_recipes.values() for s in subs}

        rows = (Ingredient.objects.filter(step__recipe__in=all_ids, is_header=False, food__isnull=False)
                .annotate(recipe_id=F('step__recipe')).select_related('food', 'unit').order_by('step__order', 'order', 'id'))
        by_recipe = defaultdict(list)
        for i in rows:
            by_recipe[i.recipe_id].append(i)

        result = {}
        for recipe_id in recipe_ids:
            ingredients = list(by_recipe[recipe_id])
            for sub_id in sub_recipes[recipe_id]:
                ingredients += by_recipe[sub_id]
            result[recipe_id] = ingredients
        return result

    def _substitutes(self, foods):
        """Available substitutes per needed food id (same rules as ``substitute_candidates_q``, matched in Python)."""
        explicit = defaultdict(set)
        for from_id, to_id in Food.substitute.through.objects.filter(from_food__in=[f.id for f in foods]).values_list('from_food', 'to_food'):
            explicit[from_id].add(to_id)
        return {
            f.id: [a for a in self.available if a.id != f.id and substitute_rules(f, a, explicit[f.id])]
            for f in foods
        }

    # ------------------------------------------------------------------ evaluation

    def _amount_of(self, food_id, unit):
        stock = self.stock.get(food_id)
        if stock is None:
            return Decimal(0), False, False
        amount, unconvertible = stock.amount_in(unit)
        return amount, unconvertible, stock.expired

    def evaluate(self, ingredient, factor, substitutes):
        """Result dict for one ingredient; ``None`` if it isn't counted."""
        food = ingredient.food
        if food is None or ingredient.is_header or food.ignore_shopping:
            return None

        needed = Decimal(ingredient.amount or 0) * Decimal(factor)
        result = {
            'ingredient_id': ingredient.id, 'food_id': food.id, 'status': MISSING,
            'needed_amount': needed, 'unit': ingredient.unit, 'own_amount': None, 'missing_amount': None,
            'expired': False, 'substitutes': [],
        }

        if food.id in self.onhand_ids:
            result['status'] = ENOUGH
            return result

        own, own_unconvertible, own_expired = self._amount_of(food.id, ingredient.unit)
        result['expired'] = own_expired
        if food.id in self.stock:
            result['own_amount'] = own

        subs = []
        for s in substitutes:
            amount, unconvertible, expired = self._amount_of(s.id, ingredient.unit)
            subs.append({'food': s, 'onhand': s.id in self.onhand_ids, 'amount': amount, 'in_stock': s.id in self.stock,
                         'unconvertible': unconvertible, 'expired': expired})
        result['substitutes'] = [{'id': s['food'].id, 'name': s['food'].name, 'onhand': s['onhand'],
                                  'amount': s['amount'] if s['in_stock'] else None} for s in subs if s['onhand'] or s['in_stock']]

        # no amount needed ("salt to taste"): any availability is enough
        if ingredient.no_amount or needed == 0:
            if food.id in self.stock:
                result['status'] = ENOUGH
            elif any(s['onhand'] or s['in_stock'] for s in subs):
                result['status'] = SUBSTITUTE
            return result

        if _covers(own, needed):
            result['status'] = ENOUGH
            return result
        if any(s['onhand'] for s in subs):
            result['status'] = SUBSTITUTE
            return result
        if any(_covers(s['amount'], needed) for s in subs):
            result['status'] = SUBSTITUTE
            result['expired'] = any(s['expired'] for s in subs if _covers(s['amount'], needed))
            return result

        total = own + sum((s['amount'] for s in subs), Decimal(0))
        if total > 0:
            result['expired'] = own_expired or any(s['expired'] for s in subs if s['amount'] > 0)
            if _covers(total, needed):
                result['status'] = COMBINED
            else:
                result['status'] = PARTIAL
                result['missing_amount'] = needed - total
            return result

        if own_unconvertible or any(s['unconvertible'] for s in subs):
            result['status'] = UNKNOWN
        return result

    def for_recipes(self, recipes, servings=None):
        """``{recipe_id: {'ingredients': [...], 'summary': {...}}}``; ``servings`` only applies when one recipe is given."""
        recipes = list(recipes)
        self._load_household()
        ingredients = self._ingredients([r.id for r in recipes])
        foods = {i.food.id: i.food for ings in ingredients.values() for i in ings}
        substitutes = self._substitutes(list(foods.values()))

        results = {}
        for recipe in recipes:
            factor = Decimal(1)
            if servings is not None and len(recipes) == 1 and recipe.servings:
                factor = Decimal(str(servings)) / Decimal(recipe.servings)
            rows = [r for r in (self.evaluate(i, factor, substitutes.get(i.food.id, [])) for i in ingredients[recipe.id]) if r is not None]
            summary = {s: 0 for s in STATUSES}
            for r in rows:
                summary[r['status']] += 1
            summary['total'] = len(rows)
            summary['available'] = sum(summary[s] for s in AVAILABLE_STATUSES)
            results[recipe.id] = {'recipe_id': recipe.id, 'servings': servings if servings is not None else recipe.servings,
                                  'ingredients': rows, 'summary': summary}
        return results


def recipe_availability(recipe, user_space, servings=None):
    return RecipeAvailability(user_space).for_recipes([recipe], servings=servings)[recipe.id]


def visible_recipes(request, ids):
    """Recipes with the given ids the requesting user may see (same rule as the recipe list)."""
    from django.db.models import Q
    return Recipe.objects.filter(space=request.space, id__in=ids).filter(
        Q(private=False) | (Q(private=True) & (Q(created_by=request.user) | Q(shared=request.user)))).distinct()
