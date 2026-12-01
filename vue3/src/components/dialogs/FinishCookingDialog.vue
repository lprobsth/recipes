<template>
    <v-dialog v-model="dialog" max-width="600px">
        <v-card :loading="loading">
            <v-closable-card-title :title="$t('FinishCooking')" :sub-title="recipe.name" v-model="dialog"></v-closable-card-title>
            <v-card-text>
                <p class="text-body-2 mb-2">{{ $t('FinishCookingHelp', {servings: servings}) }}</p>
                <v-table density="compact">
                    <tbody>
                    <tr v-for="i in ingredients" :key="i.id" class="cursor-pointer" @click="toggle(i.id!)">
                        <td style="width: 1%" class="pa-0">
                            <v-checkbox-btn :model-value="used.has(i.id!)" color="success" @click.stop="toggle(i.id!)"></v-checkbox-btn>
                        </td>
                        <td>
                            {{ i.food?.name }}
                            <div v-for="b in bookingsOf(i.id!)" :key="b.entryId" class="text-caption text-medium-emphasis">
                                − {{ formatAvailabilityAmount(b.amount, b.unitName ? {name: b.unitName} : null) }} {{ $t('FromLocation', {location: b.inventoryLocation}) }}
                                <span v-if="b.foodId != i.food?.id">({{ b.foodName }})</span>
                            </div>
                            <div v-for="m in missingOf(i.id!)" :key="'m' + m.ingredientId" class="text-caption text-warning">
                                {{ $t('NotInPantry', {amount: formatAvailabilityAmount(m.amount, m.unitName ? {name: m.unitName} : null)}) }}
                            </div>
                        </td>
                    </tr>
                    </tbody>
                </v-table>

                <v-alert v-if="result && result.reservations.length > 0" density="compact" type="info" variant="tonal" class="mt-2">
                    {{ $t('ReservationsEnd', {count: result.reservations.length}) }}
                    <span v-if="result.reservations[0].mealplanDate">({{ $t('Meal_Plan') }} {{ DateTime.fromJSDate(result.reservations[0].mealplanDate).toLocaleString(DateTime.DATE_SHORT) }})</span>
                </v-alert>

                <v-checkbox v-model="cookLog" :label="$t('AlsoCreateCookLog')" density="compact" hide-details class="mt-2"></v-checkbox>
                <template v-if="cookLog">
                    <v-rating v-model="rating" clearable hover density="compact"></v-rating>
                    <v-textarea v-model="comment" :label="$t('Comment')" rows="2" auto-grow></v-textarea>
                </template>
            </v-card-text>
            <v-card-actions>
                <v-btn color="success" prepend-icon="fa-solid fa-check" @click="finish()" :disabled="loading">{{ $t('FinishCooking') }}</v-btn>
            </v-card-actions>
        </v-card>
    </v-dialog>
</template>

<script setup lang="ts">
import {computed, PropType, ref, watch} from "vue";
import {DateTime} from "luxon";
import {ApiApi, FinishCookingResponse, Recipe} from "@/openapi";
import VClosableCardTitle from "@/components/dialogs/VClosableCardTitle.vue";
import {ErrorMessageType, PreparedMessage, useMessageStore} from "@/stores/MessageStore";
import {formatAvailabilityAmount} from "@/composables/useRecipeAvailability.ts";

/**
 * "Finish cooking": books the used ingredients out of the pantry, ends the recipe's reservations, optionally writes a cook log.
 * Used ingredients are preselected from the ticks in the recipe view; every change shows a dry run first.
 */
const dialog = defineModel<boolean>({default: false})
const props = defineProps({
    recipe: {type: Object as PropType<Recipe>, required: true},
    servings: {type: Number, required: true},
    /** ticked ingredient ids from the recipe view */
    ticked: {type: Array as PropType<number[]>, default: () => []},
})
const emit = defineEmits(['finished'])

const loading = ref(false)
const used = ref(new Set<number>())
const result = ref<FinishCookingResponse | null>(null)
const cookLog = ref(false)
const rating = ref<number | undefined>(undefined)
const comment = ref('')
let requestNumber = 0

/** ingredients with a food and an amount (only those can be booked) */
const ingredients = computed(() => props.recipe.steps.flatMap(s => s.ingredients).filter(i => i.food && !i.isHeader && i.id != undefined))

function bookingsOf(id: number) {
    return result.value?.bookings.filter(b => b.ingredientId == id) ?? []
}

function missingOf(id: number) {
    return result.value?.missing.filter(m => m.ingredientId == id) ?? []
}

function toggle(id: number) {
    used.value.has(id) ? used.value.delete(id) : used.value.add(id)
    used.value = new Set(used.value)
    dryRun()
}

function request(dryRun: boolean) {
    return new ApiApi().apiRecipeFinishCreate({
        id: props.recipe.id!, finishCookingRequest: {
            servings: props.servings, usedIngredients: [...used.value], dryRun: dryRun,
            cookLog: cookLog.value, rating: rating.value ?? null, comment: comment.value,
        }
    })
}

function dryRun() {
    const current = ++requestNumber
    loading.value = true
    request(true).then(r => {
        if (current == requestNumber) {
            result.value = r
        }
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.FETCH_ERROR, err)
    }).finally(() => {
        loading.value = false
    })
}

function finish() {
    loading.value = true
    request(false).then(r => {
        useMessageStore().addPreparedMessage(PreparedMessage.UPDATE_SUCCESS)
        dialog.value = false
        emit('finished', r)
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.UPDATE_ERROR, err)
    }).finally(() => {
        loading.value = false
    })
}

watch(dialog, (open) => {
    if (open) {
        used.value = new Set(props.ticked)
        cookLog.value = false
        rating.value = undefined
        comment.value = ''
        result.value = null
        dryRun()
    }
})
</script>
