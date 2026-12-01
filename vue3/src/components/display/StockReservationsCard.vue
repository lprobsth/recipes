<template>
    <v-card prepend-icon="fa-solid fa-lock" :title="$t('Reservations')" :loading="loading">
        <template #subtitle>
            <div class="text-wrap">{{ $t('ReservationsHelp') }}</div>
        </template>
        <v-card-text>
            <p v-if="!loading && reservations.length == 0" class="text-medium-emphasis">{{ $t('NoReservations') }}</p>
            <v-table density="compact" v-else>
                <tbody>
                <tr v-for="r in reservations" :key="r.id">
                    <td>{{ formatAvailabilityAmount(r.amount, r.unitName ? {name: r.unitName} : null) }} {{ r.food.name }}</td>
                    <td>
                        <router-link v-if="r.recipe" :to="{name: 'RecipeViewPage', params: {id: r.recipe}}">{{ r.recipeName }}</router-link>
                        <div class="text-caption text-medium-emphasis">
                            <template v-if="r.mealplanDate">{{ $t('Meal_Plan') }} {{ DateTime.fromJSDate(r.mealplanDate).toLocaleString(DateTime.DATE_SHORT) }}</template>
                            <template v-else>{{ $t('ReservedUntil', {date: DateTime.fromJSDate(r.expires).toLocaleString(DateTime.DATE_SHORT)}) }}</template>
                        </div>
                    </td>
                    <td class="text-right">
                        <v-btn size="small" variant="outlined" @click="release(r)">{{ $t('Release') }}</v-btn>
                    </td>
                </tr>
                </tbody>
            </v-table>
        </v-card-text>
    </v-card>
</template>

<script setup lang="ts">
import {onMounted, PropType, ref, watch} from "vue";
import {DateTime} from "luxon";
import {ApiApi, Food, StockReservation} from "@/openapi";
import {ErrorMessageType, PreparedMessage, useMessageStore} from "@/stores/MessageStore";
import {formatAvailabilityAmount} from "@/composables/useRecipeAvailability.ts";

/**
 * Active stock reservations of the household (stock promised to recipes on the shopping list / meal plans).
 * Releasing one makes the stock free again; finishing the recipe in the recipe view does that automatically.
 */
const props = defineProps({
    /** only show reservations of this food */
    food: {type: Object as PropType<Food | undefined>, required: false},
})

const reservations = ref([] as StockReservation[])
const loading = ref(false)

function load() {
    loading.value = true
    new ApiApi().apiStockReservationList({foodId: props.food?.id, pageSize: 100}).then(r => {
        reservations.value = r.results
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.FETCH_ERROR, err)
    }).finally(() => {
        loading.value = false
    })
}

function release(r: StockReservation) {
    new ApiApi().apiStockReservationDestroy({id: r.id!}).then(() => {
        useMessageStore().addPreparedMessage(PreparedMessage.UPDATE_SUCCESS)
        load()
    }).catch(err => {
        useMessageStore().addError(ErrorMessageType.DELETE_ERROR, err)
    })
}

watch(() => props.food?.id, () => load())
onMounted(() => load())

defineExpose({load})
</script>
