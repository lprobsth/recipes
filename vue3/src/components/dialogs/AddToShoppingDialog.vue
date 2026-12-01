<template>
    <v-dialog activator="parent" max-width="600px" v-model="dialog">
        <v-card :loading="loading">
            <v-closable-card-title :title="$t('Add_Servings_to_Shopping', {servings: servings})" v-model="dialog"></v-closable-card-title>
            <v-card-text>
                <v-model-select model="ShoppingList" chips multiple create :hint="$t('LeaveEmptyForDefaultList')" v-model="selectedShoppingLists"></v-model-select>
                <v-expansion-panels variant="accordion" v-model="panel">
                    <v-expansion-panel v-for="r in dialogRecipes" :key="r.recipe.id!" :value="r.recipe.id!">
                        <v-expansion-panel-title>{{ r.recipe.name }}</v-expansion-panel-title>
                        <v-expansion-panel-text>
                            <v-table density="compact">
                                <tbody>
                                <tr v-for="e in r.entries" :key="e.id" @click="e.checked = !e.checked; e.touched = true" class="cursor-pointer">
                                    <td style="width: 1%; text-wrap: nowrap" class="pa-0">
                                        <v-checkbox-btn v-model="e.checked" color="success" @click.stop="e.touched = true"></v-checkbox-btn>
                                    </td>
                                    <td style="width: 1%; text-wrap: nowrap" class="pr-1"
                                        v-html="calculateFoodAmount(entryAmount(e), 1, useUserPreferenceStore().userSettings.useFractions)"></td>
                                    <td style="width: 1%; text-wrap: nowrap" class="pr-1">
                                        <template v-if="e.unit"> {{ ingredientToUnitString(e.ingredient, ingredientFactor) }}</template>
                                    </td>
                                    <td>
                                        <template v-if="e.food"> {{ ingredientToFoodString(e.ingredient, ingredientFactor) }}</template>
                                        <div v-if="previewText(e)" class="text-caption text-medium-emphasis">{{ previewText(e) }}</div>
                                        <food-availability-icon v-else :food="e.food" show-label class="ms-1"></food-availability-icon>
                                        <div v-if="substituteOptions(e).length > 0" class="mt-1">
                                            <span class="text-caption text-medium-emphasis me-1">{{ $t('UseSubstitute') }}:</span>
                                            <v-chip v-for="o in substituteOptions(e)" :key="o.foodId" size="x-small" class="me-1" label color="info"
                                                    :variant="e.substituteId == o.foodId ? 'flat' : 'outlined'" @click.stop="toggleSubstitute(e, o.foodId)">
                                                {{ o.name }} ({{ $t('FreeAmount', {amount: formatAvailabilityAmount(o.freeAmount, e.unit)}) }})
                                            </v-chip>
                                        </div>
                                    </td>
                                </tr>
                                </tbody>
                            </v-table>
                        </v-expansion-panel-text>
                    </v-expansion-panel>
                </v-expansion-panels>
                <v-number-input v-model="servings" class="mt-3" control-variant="split" :label="$t('Servings')" :precision="2" :disabled="loading"></v-number-input>
                <v-switch v-model="considerStock" :label="$t('ConsiderStock')" :hint="$t('ConsiderStockHelp')" persistent-hint color="primary" density="compact"
                          v-if="useUserPreferenceStore().isAuthenticated"></v-switch>
            </v-card-text>
            <v-card-actions>
                <v-btn class="float-right" prepend-icon="$create" color="create" @click="createShoppingListRecipe()" :disabled="loading">{{ $t('Add_to_Shopping') }}</v-btn>
            </v-card-actions>
        </v-card>
    </v-dialog>
</template>

<script setup lang="ts">

import {computed, onMounted, PropType, ref, watch} from "vue";
import {useI18n} from "vue-i18n";
import VClosableCardTitle from "@/components/dialogs/VClosableCardTitle.vue";
import {ApiApi, Ingredient, MealPlan, Recipe, RecipeFlat, RecipeOverview, ShoppingList, type ShoppingListEntryBulkCreate, ShoppingListRecipe} from "@/openapi";
import {formatAvailabilityAmount} from "@/composables/useRecipeAvailability.ts";
import {ErrorMessageType, PreparedMessage, useMessageStore} from "@/stores/MessageStore";
import {ShoppingDialogRecipe, ShoppingDialogRecipeEntry} from "@/types/Shopping";
import {calculateFoodAmount} from "@/utils/number_utils";
import {useUserPreferenceStore} from "@/stores/UserPreferenceStore";
import {foodAvailability, ingredientToUnitString, ingredientToFoodString} from "@/utils/model_utils.ts";
import FoodAvailabilityIcon from "@/components/display/FoodAvailabilityIcon.vue";
import ModelSelect from "@/components/inputs/ModelSelect.vue";
import VModelSelect from "@/components/inputs/VModelSelect.vue";

const emit = defineEmits(['created'])

const props = defineProps({
    recipe: {type: Object as PropType<Recipe | RecipeFlat | RecipeOverview>, required: true},
    mealPlan: {type: Object as PropType<MealPlan>, required: false},
})

const dialog = ref(false)
const loading = ref(false)
const panel = ref(0)

const servings = ref(1)
const selectedShoppingLists = ref([] as ShoppingList[])
const recipe = ref({} as Recipe)
const relatedRecipes = ref([] as Recipe[])

const dialogRecipes = ref([] as ShoppingDialogRecipe[])

const {t} = useI18n()
/** only add what's missing from the household's stock (shopping preview); off = full amounts as before */
const considerStock = ref(true)
let previewTimer: ReturnType<typeof setTimeout> | undefined
let previewRequest = 0

const ingredientFactor = computed(() => {
    return servings.value / ((recipe.value.servings != undefined) ? recipe.value.servings : 1)
})

onMounted(() => {
    loadRecipeData()
})

/**
 * load data for the given recipe and all of its related recipes
 */
function loadRecipeData() {
    let api = new ApiApi()
    let promises: Promise<any>[] = []
    loading.value = true

    let recipeRequest = api.apiRecipeRetrieve({id: props.recipe.id!}).then(r => {
        recipe.value = r
        servings.value = r.servings ? r.servings : 1
        panel.value = r.id!
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.FETCH_ERROR, err)
    })
    promises.push(recipeRequest)

    api.apiRecipeRelatedList({id: props.recipe.id!}).then(r => {
        r.forEach(rs => {
            let p = api.apiRecipeRetrieve({id: rs.id!}).then(recipe => {
                relatedRecipes.value.push(recipe)
            })
            promises.push(p)
        })

        Promise.allSettled(promises).then(() => {
            loading.value = false

            let allRecipes = [recipe.value].concat(relatedRecipes.value)

            allRecipes.forEach(recipe => {
                let dialogRecipe = {
                    recipe: recipe,
                    entries: [] as ShoppingDialogRecipeEntry[]
                } as ShoppingDialogRecipe

                recipe.steps.forEach(step => {
                    step.ingredients.forEach(ingredient => {
                        if (!ingredient.isHeader) {
                            dialogRecipe.entries.push({
                                amount: ingredient.amount,
                                food: ingredient.food,
                                unit: ingredient.unit,
                                ingredient: ingredient,
                                checked: isCheckedByDefault(ingredient),
                            })
                        }
                    })
                })

                dialogRecipes.value.push(dialogRecipe)
            })
            loadPreview()
        })
    })
}

/**
 * asks the server what to buy for all recipes of the dialog (stock and open shopping list entries are shared)
 */
function loadPreview() {
    if (!useUserPreferenceStore().isAuthenticated || dialogRecipes.value.length == 0) {
        return
    }
    const current = ++previewRequest
    new ApiApi().apiRecipeShoppingPreviewCreate({shoppingPreviewRequest: {recipes: previewRecipes()}}).then(results => {
        if (current != previewRequest) {
            return
        }
        const byIngredient = new Map(results.flatMap(r => r.ingredients).map(i => [i.ingredientId, i]))
        dialogRecipes.value.forEach(r => r.entries.forEach(e => {
            e.preview = e.ingredient?.id ? byIngredient.get(e.ingredient.id) : undefined
        }))
        applyDefaultChecks()
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.FETCH_ERROR, err)
    })
}

/**
 * recipes of the dialog with servings and chosen substitutes, for preview and reservation
 */
function previewRecipes() {
    return dialogRecipes.value.map(r => ({
        id: r.recipe.id!,
        servings: ingredientFactor.value * (r.recipe.servings || 1),
        substitutions: r.entries.filter(e => e.substituteId && e.ingredient?.id).map(e => ({ingredientId: e.ingredient!.id!, foodId: e.substituteId!})),
    }))
}

/**
 * substitutes with free stock that can be chosen for a row (only while something is missing, or one is chosen)
 */
function substituteOptions(e: ShoppingDialogRecipeEntry) {
    const p = e.preview
    if (!considerStock.value || !p || (p.status == 'enough' && !e.substituteId)) {
        return []
    }
    return p.substituteOptions
}

function toggleSubstitute(e: ShoppingDialogRecipeEntry, foodId: number) {
    e.substituteId = e.substituteId == foodId ? undefined : foodId
    e.touched = false
    loadPreview()
}

/**
 * ticks follow the preview (buy something -> ticked) unless the user changed them
 */
function applyDefaultChecks() {
    dialogRecipes.value.forEach(r => r.entries.forEach(e => {
        if (e.touched || !e.ingredient) {
            return
        }
        if (considerStock.value && e.preview) {
            e.checked = ['partial', 'missing', 'unknown'].includes(e.preview.status)
        } else {
            e.checked = isCheckedByDefault(e.ingredient)
        }
    }))
}

/**
 * amount that goes on the list: the missing part when stock covers some of it, otherwise the scaled recipe amount
 */
function entryAmount(e: ShoppingDialogRecipeEntry) {
    if (considerStock.value && e.preview && e.preview.status == 'partial') {
        return e.preview.toBuyAmount
    }
    return e.amount * ingredientFactor.value
}

/**
 * "200 g in stock, 500 g for other recipes -> buy 300 g"
 */
function previewText(e: ShoppingDialogRecipeEntry) {
    const p = e.preview
    if (!considerStock.value || !p || ['onhand', 'ignored'].includes(p.status)) {
        return ''
    }
    const unit = e.unit
    const parts = []
    if (p.stockAmount > 0) parts.push(t('ShopStock', {amount: formatAvailabilityAmount(p.stockAmount, unit)}))
    if (p.onListAmount > 0) parts.push(t('ShopOnList', {amount: formatAvailabilityAmount(p.onListAmount, unit)}))
    if (p.reservedAmount > 0 && parts.length > 0) parts.push(t('ShopReserved', {amount: formatAvailabilityAmount(p.reservedAmount, unit)}))
    if (p.substitute) parts.push(t('ShopFromSubstitute', {amount: formatAvailabilityAmount(p.substitute.amount, unit), food: p.substitute.name}))
    if (p.status == 'unknown') {
        return t('AvailUnknown', {unit: unit?.name ?? '–'})
    }
    if (parts.length == 0) {
        return ''
    }
    const result = p.status == 'enough' ? t('ShopNothingToBuy') : t('ShopToBuy', {amount: formatAvailabilityAmount(p.toBuyAmount, unit)})
    return parts.join(', ') + ' → ' + result
}

watch(servings, () => {
    clearTimeout(previewTimer)
    previewTimer = setTimeout(loadPreview, 300)
})
watch(considerStock, () => applyDefaultChecks())

/**
 * Ingredients start unticked if the food is ignored for shopping, or if it or a substitute is on hand.
 * Stock alone doesn't untick: until amounts are compared, "in stock" may not be enough.
 */
function isCheckedByDefault(ingredient: Ingredient) {
    if (!ingredient.food) {
        return true
    }
    if (ingredient.food.ignoreShopping) {
        return false
    }
    const availability = foodAvailability(ingredient.food)
    return !(availability == 'onhand' || availability == 'substitute_onhand')
}

/**
 * creates a shopping list recipe from all selected ingredients
 */
function createShoppingListRecipe() {
    let api = new ApiApi()
    loading.value = true

    let shoppingListRecipe = {
        recipe: props.recipe.id,
        servings: servings.value,
    } as ShoppingListRecipe

    if (props.mealPlan && props.mealPlan.id) {
        shoppingListRecipe.mealplan = props.mealPlan.id!
    }

    let shoppingListEntries = {
        entries: [],
        shoppingListsIds: selectedShoppingLists.value.map(sl => sl.id!)
    } as ShoppingListEntryBulkCreate

    dialogRecipes.value.forEach(dialogRecipe => {
        dialogRecipe.entries.forEach(entry => {
            if (entry.checked) {
                shoppingListEntries.entries.push({
                    amount: entryAmount(entry),
                    foodId: entry.food ? entry.food.id! : null,
                    unitId: entry.unit ? entry.unit.id! : null,
                    ingredientId: entry.ingredient ? entry.ingredient.id! : null,
                })
            }
        })
    })

    api.apiShoppingListRecipeCreate({shoppingListRecipe: shoppingListRecipe}).then(slr => {
        api.apiShoppingListRecipeBulkCreateEntriesCreate({id: slr.id!, shoppingListEntryBulkCreate: shoppingListEntries}).then(r => {
            if (considerStock.value && useUserPreferenceStore().isAuthenticated) {
                // reserve the stock (and chosen substitutes) this recipe uses, so later recipes don't count it again;
                // rows that are covered by stock but bought anyway don't reserve
                const skipIngredients = dialogRecipes.value.flatMap(dr => dr.entries)
                    .filter(e => e.checked && e.preview?.status == 'enough' && e.ingredient?.id).map(e => e.ingredient!.id!)
                return api.apiShoppingListRecipeReserveCreate({id: slr.id!, shoppingPreviewRequest: {recipes: previewRecipes(), skipIngredients: skipIngredients}})
            }
        }).then(() => {
            useMessageStore().addPreparedMessage(PreparedMessage.CREATE_SUCCESS)
            dialog.value = false
            emit('created')
        }).catch(err => {
            useMessageStore().addError(ErrorMessageType.CREATE_ERROR, err)
        }).finally(() => {
            loading.value = false
        })
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.CREATE_ERROR, err)
    })
}

</script>

<style scoped>

</style>