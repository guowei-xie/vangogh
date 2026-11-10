<template>
  <AssetCrudPage
    title="指标定义"
    storage-key="metric"
    create-title="新建指标"
    :create-width="640"
    detail-title-prefix="指标详情"
    drawer-size="52%"
    :api="metricsApi"
    :archived="archived"
    active-path="/content/metrics"
    archived-path="/content/metrics/archived"
    :form-init="formInit"
    :form-to-create="formToCreate"
    :detail-to-edit="detailToEdit"
    :edit-to-patch="editToPatch"
    :validate-create="validate"
  >
    <template #create-form="{ form }">
      <el-form-item label="code"><el-input v-model="form.code" /></el-form-item>
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="单位">
        <el-input v-model="form.unit" placeholder="可选，如 元、%、次" />
      </el-form-item>
      <el-form-item label="drilldown_dims">
        <el-input v-model="form.dimsText" placeholder="维度 code 列表，逗号分隔" />
      </el-form-item>
      <el-form-item label="definition">
        <PlainTextarea v-model="form.definition" :min-rows="8" :max-rows="18" />
      </el-form-item>
    </template>

    <template #detail-view="{ detail }">
      <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
      <el-descriptions-item label="单位">{{ detail.unit || '—' }}</el-descriptions-item>
      <el-descriptions-item label="drilldown_dims">
        <template v-if="(detail.drilldown_dims || []).length">
          <el-tag
            v-for="d in detail.drilldown_dims"
            :key="d"
            size="small"
            type="info"
            effect="plain"
            style="margin-right: 4px"
          >
            {{ d }}
          </el-tag>
        </template>
        <span v-else style="color: var(--ht-text-muted)">—</span>
      </el-descriptions-item>
      <el-descriptions-item label="definition">
        <CodeBlock :value="detail.definition" language="sql" height="260px" />
      </el-descriptions-item>
    </template>

    <template #detail-edit="{ form }">
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="单位"><el-input v-model="form.unit" /></el-form-item>
      <el-form-item label="drilldown_dims">
        <el-input v-model="form.dimsText" placeholder="逗号分隔" />
      </el-form-item>
      <el-form-item label="definition">
        <PlainTextarea v-model="form.definition" :min-rows="10" :max-rows="22" />
      </el-form-item>
    </template>
  </AssetCrudPage>
</template>

<script setup lang="ts">
import AssetCrudPage from '../../components/AssetCrudPage.vue'
import PlainTextarea from '../../components/PlainTextarea.vue'
import CodeBlock from '../../components/CodeBlock.vue'
import {
  metricsApi,
  type MetricDetail,
  type MetricPatchReq,
  type MetricReq,
} from '../../api/content'

defineProps<{ archived?: boolean }>()

function parseDims(s: unknown): string[] | null {
  const list = String(s ?? '').split(',').map((x) => x.trim()).filter(Boolean)
  return list.length ? list : null
}

function formInit() {
  return { code: '', name: '', definition: '', unit: '', dimsText: '' }
}

function validate(form: Record<string, unknown>): string | null {
  if (!form.code || !form.name || !form.definition) return 'code/名称/definition 必填'
  return null
}

function formToCreate(form: Record<string, unknown>): MetricReq {
  return {
    code: String(form.code),
    name: String(form.name),
    definition: String(form.definition),
    unit: form.unit ? String(form.unit) : null,
    drilldown_dims: parseDims(form.dimsText),
  }
}

function detailToEdit(d: MetricDetail) {
  return {
    name: d.name,
    unit: d.unit ?? '',
    dimsText: (d.drilldown_dims || []).join(', '),
    definition: d.definition,
  }
}

function editToPatch(form: Record<string, unknown>): MetricPatchReq {
  return {
    name: String(form.name),
    unit: form.unit ? String(form.unit) : null,
    drilldown_dims: parseDims(form.dimsText),
    definition: String(form.definition),
  }
}
</script>
