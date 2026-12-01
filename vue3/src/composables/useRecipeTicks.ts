import {inject, InjectionKey, provide, reactive, Ref, watch} from "vue";
import {Recipe} from "@/openapi";

/**
 * Ticked steps of the recipe being cooked (by step id), provided by the recipe view to StepView.
 */
export const RECIPE_STEP_TICKS_KEY: InjectionKey<Set<number>> = Symbol('recipeStepTicks')

const STORAGE_PREFIX = 'tandoor_recipe_ticks_'

type StoredTicks = { ingredients: number[], steps: number[] }

function storageKey(recipeId: number) {
    return STORAGE_PREFIX + recipeId
}

/**
 * Ingredient and step ticks of a recipe, kept in the browser per recipe while cooking (a reload doesn't lose them).
 * Ingredient ticks live on the ingredient objects (``checked``), step ticks in a provided set.
 */
export function useRecipeTicks(recipe: Ref<Recipe>) {
    const stepTicks = reactive(new Set<number>())
    provide(RECIPE_STEP_TICKS_KEY, stepTicks)

    function allIngredients() {
        const steps = recipe.value?.steps ?? []
        return steps.flatMap(s => [...s.ingredients, ...(s.stepRecipeData?.steps ?? []).flatMap((sub: any) => sub.ingredients ?? [])])
    }

    /** ids of the ticked ingredients */
    function tickedIngredientIds(): number[] {
        return allIngredients().filter(i => i.checked && i.id != undefined).map(i => i.id!)
    }

    function save() {
        const id = recipe.value?.id
        if (!id) {
            return
        }
        const data: StoredTicks = {ingredients: tickedIngredientIds(), steps: [...stepTicks]}
        if (data.ingredients.length == 0 && data.steps.length == 0) {
            localStorage.removeItem(storageKey(id))
        } else {
            localStorage.setItem(storageKey(id), JSON.stringify(data))
        }
    }

    function restore() {
        const id = recipe.value?.id
        if (!id) {
            return
        }
        let data: StoredTicks | null = null
        try {
            data = JSON.parse(localStorage.getItem(storageKey(id)) ?? 'null')
        } catch {
            data = null
        }
        if (!data) {
            return
        }
        const ingredientIds = new Set(data.ingredients)
        allIngredients().forEach(i => {
            if (i.id != undefined && ingredientIds.has(i.id)) {
                (i as any).checked = true
            }
        })
        stepTicks.clear()
        data.steps.forEach(s => stepTicks.add(s))
    }

    /** clears all ingredient and step ticks */
    function reset() {
        allIngredients().forEach(i => (i as any).checked = false)
        stepTicks.clear()
        save()
    }

    // restore when the recipe (or its steps) is loaded, save whenever a tick changes
    watch(() => [recipe.value?.id, recipe.value?.steps], () => restore(), {immediate: true})
    watch(() => [tickedIngredientIds().join(','), [...stepTicks].join(',')], () => save())

    return {stepTicks, tickedIngredientIds, reset}
}

/**
 * step tick state for StepView; undefined outside of a recipe view that provides it
 */
export function useStepTicks() {
    return inject(RECIPE_STEP_TICKS_KEY, undefined)
}
