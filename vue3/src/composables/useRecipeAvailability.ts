import {computed, inject, InjectionKey, provide, ref, Ref, watch} from "vue";
import {ApiApi, Recipe, RecipeAvailability, RecipeAvailabilityIngredient, RecipeAvailabilitySummary} from "@/openapi";
import {useUserPreferenceStore} from "@/stores/UserPreferenceStore";

/**
 * Amount-aware availability of the ingredients of the recipe being viewed, keyed by ingredient id.
 * Provided by the recipe view, read by FoodAvailabilityIcon (deep inside steps and sub-recipes).
 */
export const RECIPE_AVAILABILITY_KEY: InjectionKey<Ref<Map<number, RecipeAvailabilityIngredient>>> = Symbol('recipeAvailability')

const RELOAD_DELAY_MS = 300

/**
 * Loads GET /api/recipe/{id}/availability/ for the given servings (reloads debounced when they change)
 * and provides the per-ingredient results to all child components.
 */
export function useRecipeAvailability(recipe: Ref<Recipe>, servings: Ref<number>) {
    const availability = ref<RecipeAvailability | null>(null)
    const byIngredient = computed(() => new Map((availability.value?.ingredients ?? []).map(i => [i.ingredientId, i])))
    provide(RECIPE_AVAILABILITY_KEY, byIngredient)

    let timer: ReturnType<typeof setTimeout> | undefined
    let requestNumber = 0

    function load() {
        const id = recipe.value?.id
        if (!id || !useUserPreferenceStore().isAuthenticated) {
            availability.value = null
            return
        }
        const current = ++requestNumber
        new ApiApi().apiRecipeAvailabilityRetrieve({id: id, servings: servings.value}).then(r => {
            // a slower, older request must not overwrite a newer result
            if (current == requestNumber) {
                availability.value = r
            }
        }).catch(() => {
            // availability is additional information, the recipe works without it
        })
    }

    watch([() => recipe.value?.id, servings, () => recipe.value?.steps], () => {
        clearTimeout(timer)
        timer = setTimeout(load, RELOAD_DELAY_MS)
    }, {immediate: true})

    return {availability, reload: load}
}

/**
 * Per-ingredient result for the given ingredient id, if the recipe view provided one.
 */
export function useIngredientAvailability() {
    return inject(RECIPE_AVAILABILITY_KEY, ref(new Map<number, RecipeAvailabilityIngredient>()))
}

/**
 * amount for tooltips: at most two decimals, local number format
 */
export function formatAvailabilityAmount(amount: number | null | undefined, unit?: { name: string } | null) {
    if (amount == null) {
        return ''
    }
    const rounded = Math.round(amount * 100) / 100
    return unit ? `${rounded.toLocaleString()} ${unit.name}` : rounded.toLocaleString()
}

const OVERVIEW_BATCH_SIZE = 100

/**
 * Availability summaries ("5/7") for a list of recipes, e.g. recipe cards; one request per 100 recipes.
 * Reloads when the list of recipe ids changes. Empty for share links and when the device setting is off.
 */
export function useRecipeAvailabilitySummaries(recipes: Ref<Array<{ id?: number }>>) {
    const summaries = ref(new Map<number, RecipeAvailabilitySummary>())
    let requestNumber = 0

    function load(ids: number[]) {
        const current = ++requestNumber
        if (ids.length == 0 || !useUserPreferenceStore().isAuthenticated || !useUserPreferenceStore().deviceSettings.recipe_showAvailabilityOnCards) {
            summaries.value = new Map()
            return
        }
        const api = new ApiApi()
        const batches = []
        for (let i = 0; i < ids.length; i += OVERVIEW_BATCH_SIZE) {
            batches.push(api.apiRecipeAvailabilityList({ids: ids.slice(i, i + OVERVIEW_BATCH_SIZE).join(',')}))
        }
        Promise.all(batches).then(results => {
            if (current == requestNumber) {
                summaries.value = new Map(results.flat().map(r => [r.recipeId, r.summary]))
            }
        }).catch(() => {
            // the chips are additional information, the list works without them
        })
    }

    watch(() => recipes.value.map(r => r.id).filter((id): id is number => id != undefined).join(','), (ids) => {
        load(ids ? ids.split(',').map(Number) : [])
    }, {immediate: true})
    watch(() => useUserPreferenceStore().deviceSettings.recipe_showAvailabilityOnCards, () => {
        load(recipes.value.map(r => r.id).filter((id): id is number => id != undefined))
    })

    return summaries
}
