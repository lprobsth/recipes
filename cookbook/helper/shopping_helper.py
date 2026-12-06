
from decimal import Decimal

from django.db.models import F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext as _

from cookbook.connectors.connector_manager import ActionType, ConnectorManager
from cookbook.helper.food_availability_helper import onhand_q, substitute_available_q
from cookbook.helper.permission_helper import get_household_user_ids, CustomRecipePermission
from cookbook.models import Food, Ingredient, MealPlan, Recipe, ShoppingListEntry, ShoppingListRecipe, SupermarketCategoryRelation


def shopping_helper(qs, request):
    supermarket = request.query_params.get('supermarket', None)
    checked = request.query_params.get('checked', 'recent')
    supermarket_order = [F('food__supermarket_category__name').asc(nulls_first=True), 'food__name']

    # TODO created either scheduled task or startup task to delete very old shopping list entries
    # TODO create user preference to define 'very old'
    if supermarket:
        supermarket_categories = SupermarketCategoryRelation.objects.filter(supermarket=supermarket, category=OuterRef('food__supermarket_category'))
        qs = qs.annotate(supermarket_order=Coalesce(Subquery(supermarket_categories.values('order')), Value(9999)))
        supermarket_order = ['supermarket_order'] + supermarket_order
    if checked in ['false', 0, '0']:
        qs = qs.filter(checked=False)
    elif checked in ['true', 1, '1']:
        qs = qs.filter(checked=True)
    elif checked in ['recent']:
        supermarket_order = ['checked'] + supermarket_order

    return qs.distinct().order_by(*supermarket_order).select_related('unit', 'food', 'ingredient', 'created_by', 'list_recipe', 'list_recipe__mealplan', 'list_recipe__recipe')


class RecipeShoppingEditor():
    def __init__(self, request, user=None, space=None, **kwargs):
        self.created_by = request.user
        self.space = request.space
        self.request = request
        self._kwargs = {**kwargs}

        if user:
            self.created_by = user

        if space:
            self.space = space

        self.mealplan = self._kwargs.get('mealplan', None)
        if type(self.mealplan) in [int, float]:
            self.mealplan = MealPlan.objects.filter(id=self.mealplan, space=self.space).first()
        if isinstance(self.mealplan, dict):
            self.mealplan = MealPlan.objects.filter(id=self.mealplan['id'], space=self.space).first()
        self.id = self._kwargs.get('id', None)

        self._shopping_list_recipe = self.get_shopping_list_recipe(self.id, self.created_by, self.space)

        if self._shopping_list_recipe:
            # created_by needs to be sticky to original creator as it is 'their' shopping list
            # changing shopping list created_by can shift some items to new owner which may not share in the other direction
            self.created_by = getattr(self._shopping_list_recipe.entries.first(), 'created_by', self.created_by)

        self.recipe = getattr(self._shopping_list_recipe, 'recipe', None) or self._kwargs.get('recipe', None) or getattr(self.mealplan, 'recipe', None)
        if type(self.recipe) in [int, float]:
            self.recipe = Recipe.objects.filter(id=self.recipe, space=self.space).first()

        try:
            self.servings = float(self._kwargs.get('servings', None))
        except (ValueError, TypeError):
            self.servings = getattr(self._shopping_list_recipe, 'servings', None) or getattr(self.mealplan, 'servings', None) or getattr(self.recipe, 'servings', None)

    @property
    def _recipe_servings(self):
        return getattr(self.recipe, 'servings', None) or getattr(getattr(self.mealplan, 'recipe', None), 'servings',
                                                                 None) or getattr(getattr(self._shopping_list_recipe, 'recipe', None), 'servings', None)

    @property
    def _servings_factor(self):
        return Decimal(self.servings) / Decimal(self._recipe_servings)


    @staticmethod
    def get_shopping_list_recipe(id, user, space):
        # TODO this sucks since it wont find SLR's that no longer have any entries
        owner_user_space = user.userspace_set.filter(space=space).first()
        user_ids = get_household_user_ids(owner_user_space)

        return ShoppingListRecipe.objects.filter(id=id, space=space).filter(
            Q(entries__created_by=user)
            | Q(entries__created_by__in=user_ids)
        ).prefetch_related('entries').first()

    def get_recipe_ingredients(self, id, exclude_onhand=False):
        queryset = Ingredient.objects.filter(step__recipe__id=id, food__ignore_shopping=False, space=self.space)
        if exclude_onhand:
            # skip food that is on hand, or has a substitute that is on hand; stock alone is not enough to skip,
            # because the amount isn't compared yet
            owner_user_space = self.created_by.userspace_set.filter(space=self.space).first()
            onhand = Food.objects.filter(onhand_q(get_household_user_ids(owner_user_space)))
            queryset = queryset.exclude(food__in=onhand).exclude(food__in=Food.objects.filter(substitute_available_q(onhand)))
        return queryset

    @property
    def _include_related(self):
        return self.created_by.userpreference.mealplan_autoinclude_related

    @property
    def _exclude_onhand(self):
        return self.created_by.userpreference.mealplan_autoexclude_onhand

    def create(self, **kwargs):
        """
        ingredients: ingredient ids to add (default: all of the recipe, plus related recipes per user preference)
        consider_stock: True = only the part missing from the household's stock is added and the used stock is reserved
            (food on hand is skipped); False = full amounts; None (default) = True only without explicit ingredients
            and with the user preference "exclude food on hand" (previous behaviour)
        substitutions: {ingredient id: substitute food id} whose free stock may cover the ingredient (with consider_stock)
        shopping_lists: shopping list ids for the new entries (default: the food's lists)
        """
        ingredients = kwargs.get('ingredients', None)
        consider_stock = kwargs.get('consider_stock', None)
        stock_aware = consider_stock if consider_stock is not None else (not ingredients and self._exclude_onhand)
        substitutions = kwargs.get('substitutions') or {}
        self._shopping_lists = kwargs.get('shopping_lists', None)
        if servings := kwargs.get('servings', None):
            self.servings = float(servings)

        if mealplan := kwargs.get('mealplan', None):
            if isinstance(mealplan, dict):
                self.mealplan = MealPlan.objects.filter(id=mealplan['id'], space=self.space).first()
            else:
                self.mealplan = mealplan
            self.recipe = mealplan.recipe
        elif recipe := kwargs.get('recipe', None):
            self.recipe = recipe

        crp = CustomRecipePermission()
        if not crp.has_object_permission(self.request, None, self.recipe):
            return False

        if not self.servings:
            self.servings = getattr(self.mealplan, 'servings', None) or getattr(self.recipe, 'servings', 1.0)

        self._shopping_list_recipe = ShoppingListRecipe.objects.create(recipe=self.recipe, mealplan=self.mealplan, servings=self.servings, space=self.space, created_by=self.created_by)

        querysets = []
        if ingredients:
            querysets.append(Ingredient.objects.filter(id__in=list(ingredients), food__ignore_shopping=False, space=self.space))
        elif self._include_related:
            related = self.recipe.get_related_recipes()
            querysets.append(self.get_recipe_ingredients(self.recipe.id, exclude_onhand=stock_aware).exclude(food__recipe__in=related))
            for r in related:
                querysets.append(self.get_recipe_ingredients(r.id, exclude_onhand=stock_aware).exclude(food__recipe__in=related))
        else:
            querysets.append(self.get_recipe_ingredients(self.recipe.id, exclude_onhand=stock_aware))

        # stock-aware: only the part that isn't in stock yet goes on the list, and the used stock (and chosen substitutes) is reserved
        amounts, allocation = self._stock_aware_amounts(querysets, substitutions) if stock_aware else (None, None)
        for qs in querysets:
            self._add_ingredients(qs, amounts=amounts)
        if allocation:
            from cookbook.helper.shopping_allocation_helper import create_reservations
            create_reservations(allocation, user=self.created_by, space=self.space, recipe=self.recipe,
                                list_recipe=self._shopping_list_recipe, mealplan=self.mealplan)

        return True

    def _stock_aware_amounts(self, querysets, substitutions=None):
        """({ingredient id: amount to buy, or None to skip}, allocation results) from the shared stock allocation (see shopping_allocation_helper)."""
        from cookbook.helper.shopping_allocation_helper import ENOUGH, IGNORED, ONHAND, ShoppingAllocation

        factor = self._servings_factor
        items = [(i, factor) for qs in querysets for i in qs.select_related('food', 'food__space', 'unit') if i.food]
        owner_user_space = self.created_by.userspace_set.filter(space=self.space).first()
        results = ShoppingAllocation(owner_user_space, exclude_shopping_list_recipe=self._shopping_list_recipe).allocate(items, substitutions)
        return {r['ingredient_id']: (None if r['status'] in (ENOUGH, ONHAND, IGNORED) else r['to_buy_amount']) for r in results}, results

    def add(self, **kwargs):
        return

    def edit(self, servings=None, ingredients=None, **kwargs):
        if servings:
            self.servings = servings

        self._delete_ingredients(ingredients=ingredients)
        # need to check if there is a SLR because its possible it cant be found if all entries are deleted
        if self._shopping_list_recipe and self.servings != self._shopping_list_recipe.servings:
            self.edit_servings()
        self._add_ingredients(ingredients=ingredients)
        return True

    def edit_servings(self, servings=None, **kwargs):
        if servings:
            self.servings = servings
        if id := kwargs.get('id', None):
            self._shopping_list_recipe = self.get_shopping_list_recipe(id, self.created_by, self.space)
        if not self.servings:
            raise ValueError(_("You must supply a servings size"))

        if self._shopping_list_recipe.servings == self.servings:
            return True

        for sle in ShoppingListEntry.objects.filter(list_recipe=self._shopping_list_recipe):
            if sle.ingredient: # TODO temporarily dont scale manual entries until ingredient_amount or some other base amount has been migrated to SLE
                sle.amount = sle.ingredient.amount * Decimal(self._servings_factor)
                sle.save()
        self._shopping_list_recipe.servings = self.servings
        self._shopping_list_recipe.save()
        return True

    def delete(self, **kwargs):
        try:
            # removing a recipe before it was bought frees its reserved stock; once everything is checked (bought),
            # the stock stays reserved for cooking until the recipe is finished or the reservation expires
            from cookbook.models import StockReservation
            slr = self._shopping_list_recipe
            entries = slr.entries.all()
            if not entries.exists() or entries.filter(checked=False).exists():
                StockReservation.objects.filter(list_recipe=slr, released_at__isnull=True).update(released_at=timezone.now())
            slr.delete()
            return True
        except BaseException:
            return False

    def _add_ingredients(self, ingredients=None, amounts=None):
        """amounts: optional {ingredient id: amount or None}; None skips the ingredient, missing ids use the scaled recipe amount"""
        if not ingredients:
            return
        elif isinstance(ingredients, list):
            ingredients = Ingredient.objects.filter(id__in=ingredients, food__ignore_shopping=False)
        existing = self._shopping_list_recipe.entries.filter(ingredient__in=ingredients).values_list('ingredient__pk', flat=True)
        add_ingredients = ingredients.exclude(id__in=existing)

        entries = []
        for i in [x for x in add_ingredients if x.food]:
            amount = i.amount * Decimal(self._servings_factor)
            if amounts is not None and i.id in amounts:
                if amounts[i.id] is None:
                    continue
                amount = amounts[i.id]
            entry = ShoppingListEntry(
                list_recipe=self._shopping_list_recipe,
                food=i.food,
                unit=i.unit,
                ingredient=i,
                amount=amount,
                created_by=self.created_by,
                space=self.space,
            )
            entries.append(entry)

        ShoppingListEntry.objects.bulk_create(entries)
        ConnectorManager.add_work(ActionType.CREATED, *entries)
        for e in entries:
            if getattr(self, '_shopping_lists', None) is not None:
                e.shopping_lists.set(self._shopping_lists)
            elif e.food.shopping_lists.count() > 0:
                e.shopping_lists.set(e.food.shopping_lists.all())

    # deletes shopping list entries not in ingredients list
    def _delete_ingredients(self, ingredients=None):
        if not ingredients:
            return
        to_delete = self._shopping_list_recipe.entries.exclude(ingredient__in=ingredients)
        ShoppingListEntry.objects.filter(id__in=to_delete).delete()
        self._shopping_list_recipe = self.get_shopping_list_recipe(self.id, self.created_by, self.space)
