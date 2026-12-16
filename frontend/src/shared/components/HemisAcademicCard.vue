<script setup lang="ts">
/**
 * HEMIS akademik ma'lumotlari (faqat o'qish) — talaba yoki xodim.
 * Ma'lumot HEMIS sync / login paytida yangilanadi, LMS'da tahrirlanmaydi.
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import UiCard from '@shared/components/ui/UiCard.vue'
import type { HemisAcademicInfo, HemisCodeName } from '@shared/types/auth'

const props = defineProps<{ info: HemisAcademicInfo | null | undefined }>()
const { t } = useI18n()

function cn(v: HemisCodeName | null | undefined): string | null {
  if (!v) return null
  return v.name || v.code
}

const rows = computed<{ label: string; value: string }[]>(() => {
  const a = props.info
  if (!a || a.kind === 'none') return []
  const out: [string, string | number | null | undefined][] =
    a.kind === 'student'
      ? [
          ['student_id_number', a.student_id_number],
          ['faculty', a.faculty?.name],
          ['specialty', a.specialty?.name],
          ['group', a.group?.name],
          ['course_level', a.course_level ? t('hemis_academic.course_n', { n: a.course_level }) : null],
          ['education_type', cn(a.education_type)],
          ['education_form', cn(a.education_form)],
          ['payment_form', cn(a.payment_form)],
          ['student_status', cn(a.student_status)],
          ['education_year', a.education_year],
          ['avg_gpa', a.avg_gpa],
          ['avg_grade', a.avg_grade],
          ['total_credit', a.total_credit],
        ]
      : [
          ['employee_id_number', a.employee_id_number],
          ['faculty', a.faculty?.name],
          ['department', a.department?.name],
          ['staff_position', cn(a.staff_position)],
          ['employee_type', cn(a.employee_type)],
          ['employment_form', cn(a.employment_form)],
          ['employment_staff', cn(a.employment_staff)],
          ['employee_status', cn(a.employee_status)],
          ['year_of_enter', a.year_of_enter],
          ['contract_number', a.contract_number],
          ['contract_date', a.contract_date ? new Date(a.contract_date).toLocaleDateString() : null],
        ]
  return out
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => ({ label: t(`hemis_academic.${k}`), value: String(v) }))
})

const syncedAt = computed(() =>
  props.info?.hemis_last_synced_at
    ? new Date(props.info.hemis_last_synced_at).toLocaleString()
    : null,
)
</script>

<template>
  <UiCard v-if="rows.length" :title="t('hemis_academic.title')">
    <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-3">
      <div v-for="r in rows" :key="r.label" class="min-w-0">
        <dt class="text-[11px] uppercase tracking-wide text-muted-foreground">{{ r.label }}</dt>
        <dd class="text-[13px] font-medium break-words">{{ r.value }}</dd>
      </div>
    </dl>
    <p v-if="syncedAt" class="mt-4 text-[11px] text-muted-foreground">
      {{ t('hemis_academic.synced_at', { at: syncedAt }) }}
    </p>
  </UiCard>
</template>
