import {ApiApi, Food, FoodAvailability, Ingredient, Recipe, Unit} from "@/openapi";

/**
 * Returns true if the amount should be treated as singular (exactly 1).
 * Uses epsilon comparison to handle floating point imprecision.
 */
export function isSingularAmount(amount: number): boolean {
    return Math.abs(amount - 1) < 0.0001
}

/**
 * returns a string representing an ingredient
 * @param ingredient
 */
export function ingredientToString(ingredient: Ingredient) {
    let content = []

    if (ingredient == undefined) {
        return ''
    }

    if (ingredient.amount != 0) {
        content.push(ingredient.amount)
    }
    if (ingredient.unit) {
        content.push(ingredientToUnitString(ingredient, 1))
    }
    if (ingredient.food) {
        content.push(ingredientToFoodString(ingredient, 1))
    }
    if (ingredient.note) {
        content.push(`(${ingredient.note})`)
    }
    return content.join(' ')
}

/**
 * returns the food string from an ingredient, pluralizing if necessary
 * @param ingredient
 * @param ingredientFactor
 * @return food string or empty string if no food is available for the given ingredient
 */
export function ingredientToFoodString(ingredient: Ingredient, ingredientFactor: number) {
    if (ingredient.food) {
        return pluralString(ingredient.food, ingredient.amount * ingredientFactor, ingredient.noAmount)
    } else {
        return ''
    }
}

/**
 * determines if food or unit should be shown as plural or not
 * @param object object to show (food or unit)
 * @param amount amount given in display
 * @param noAmount if true, always return singular
 */
export function pluralString(object: Food | Unit, amount: number = 1, noAmount: boolean = false) {
    if (noAmount || !object.pluralName) {
        return object.name ?? ''
    }
    if (isSingularAmount(amount)) {
        return object.name ?? ''
    }
    return object.pluralName
}

/**
 * returns the unit name from an ingredient, pluralizing if necessary
 * @param ingredient
 * @param ingredientFactor
 * @return unit name or empty string if no food is available for the given ingredient
 */
export function ingredientToUnitString(ingredient: Ingredient, ingredientFactor: number) {
    if (!ingredient.unit) return ''
    if (!ingredient.unit.pluralName || ingredient.noAmount) return ingredient.unit.name ?? ''
    if (isSingularAmount(ingredient.amount * ingredientFactor)) return ingredient.unit.name ?? ''
    return ingredient.unit.pluralName
}

/**
 * returns a list of all ingredients used by the given recipe
 * @param recipe recipe to return ingredients for
 * @param t useI18N object to use for translation
 * @param options options object for list generation
 *                showStepHeaders - add steps as a header ingredient if it's configured on the step
 */
export function getRecipeIngredients(recipe: Recipe, t: any, options: { showStepHeaders: boolean } = {showStepHeaders: false}) {
    let ingredients = [] as Ingredient[]
    recipe.steps.forEach((step, index) => {
        if (step.showAsHeader && options.showStepHeaders && recipe.steps.length > 1 && (step.ingredients.length > 0 || step.name != '')) {
            ingredients.push({
                amount: 0,
                unit: null,
                food: null,
                note: (step.name !== '') ? step.name : t('Step') + ' ' + (index + 1),
                isHeader: true
            } as Ingredient)
        }
        ingredients = ingredients.concat(step.ingredients)
    })
    return ingredients
}

export type FoodAvailabilityState = 'onhand' | 'substitute_onhand' | 'in_stock' | 'substitute_in_stock'

/**
 * Whether the household has a food, first match wins:
 * on hand -> substitute on hand -> in stock -> substitute in stock -> null.
 * "On hand" = always there (flag, no amount), "in stock" = inventory amount > 0.
 * Foods set to "ignore shopping" return null.
 * @param food food to check
 */
export function foodAvailability(food: Food | null | undefined): FoodAvailabilityState | null {
    if (!food || food.ignoreShopping) {
        return null
    }
    // the API returns [] instead of false for anonymous users (share links), so compare strictly
    if (food.foodOnhand === true) {
        return 'onhand'
    }
    if (food.substituteOnhand === true) {
        return 'substitute_onhand'
    }
    if (food.foodInStock === true) {
        return 'in_stock'
    }
    if (food.substituteInStock === true) {
        return 'substitute_in_stock'
    }
    return null
}

const FOOD_AVAILABILITY_CACHE_MS = 60 * 1000
const foodAvailabilityCache = new Map<number, { time: number, request: Promise<FoodAvailability> }>()

/**
 * Loads the availability of a food including its resolved substitutes (GET /api/food/{id}/availability/).
 * Results are cached for a minute, so tooltips don't request the same food over and over.
 * @param foodId food to load
 * @param force skip the cache, e.g. after the food was saved
 */
export function loadFoodAvailability(foodId: number, force: boolean = false): Promise<FoodAvailability> {
    const cached = foodAvailabilityCache.get(foodId)
    if (!force && cached && Date.now() - cached.time < FOOD_AVAILABILITY_CACHE_MS) {
        return cached.request
    }
    const request = new ApiApi().apiFoodAvailabilityRetrieve({id: foodId})
    request.catch(() => foodAvailabilityCache.delete(foodId))
    foodAvailabilityCache.set(foodId, {time: Date.now(), request: request})
    return request
}
