<template>
  <AssetCrudPage
    title="SQL 模板"
    storage-key="sql_template"
    create-title="新建 SQL 模板"
    :create-width="720"
    detail-title-prefix="SQL 模板"
    drawer-size="64%"
    :api="sqlTemplatesApi"
    :archived="archived"
    active-path="/content/sql-templates"
    archived-path="/content/sql-templates/archived"
    :form-init="formInit"
    :form-to-create="formToCreate"
    :detail-to-edit="detailToEdit"
    :edit-to-patch="editToPatch"
    :validate-create="validate"
  >
    <template #create-form="{ form }">
      <el-form-item label="code"><el-input v-model="form.code" /></el-form-item>
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="owner"><el-input v-model="form.owner" /></el-form-item>
      <el-form-item label="sql">
        <PlainTextarea v-model="form.sql" :min-rows="10" :max-rows="20" />
      </el-form-item>
      <el-form-item label="params_schema">
        <PlainTextarea v-model="form.paramsText" :min-rows="6" :max-rows="16" />
      </el-form-item>
    </template>

    <template #detail-view="{ detail }">
      <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
      <el-descriptions-item label="owner">{{ detail.owner || '—' }}</el-descriptions-item>
      <el-descriptions-item label="sql">
        <CodeBlock :value="detail.sql" language="sql" height="280px" />
      </el-descriptions-item>
      <el-descriptions-item label="params_schema">
        <CodeBlock
          :value="JSON.stringify(detail.params_schema, null, 2)"
          language="json"
          height="180px"
        />
      </el-descriptions-item>
    </template>

    <template #detail-edit="{ form }">
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="owner"><el-input v-model="form.owner" /></el-form-item>
      <el-form-item label="sql">
        <PlainTextarea v-model="form.sql" :min-rows="12" :max-rows="24" />
      </el-form-item>
      <el-form-item label="params_schema">
        <PlainTextarea v-model="form.paramsText" :min-rows="6" :max-rows="16" />
      </el-form-item>
    </template>
  </AssetCrudPage>
</template>

<script setup lang="ts">
import AssetCrudPage from '../../components/AssetCrudPage.vue'
import PlainTextarea from '../../components/PlainTextarea.vue'
import CodeBlock from '../../components/CodeBlock.vue'
import { parseParamsSchema } from '../../utils/paramsSchema'
import {
  sqlTemplatesApi,
  type SqlTemplateDetail,
  type SqlTemplatePatchReq,
  type SqlTemplateReq,
} from '../../api/content'

defineProps<{ archived?: boolean }>()

function formInit() {
  return { code: '', name: '', sql: '', owner: '', paramsText: '[]' }
}

function validate(form: Record<string, unknown>): string | null {
  if (!form.code || !form.name || !form.sql) return 'code/名称/sql 必填'
  return null
}

function formToCreate(form: Record<string, unknown>): SqlTemplateReq | null {
  const params = parseParamsSchema(form.paramsText)
  if (params === null) return null
  return {
    code: String(form.code),
    name: String(form.name),
    sql: String(form.sql),
    owner: form.owner ? String(form.owner) : null,
    params_schema: params,
  }
}

function detailToEdit(d: SqlTemplateDetail) {
  return {
    name: d.name,
    owner: d.owner ?? '',
    sql: d.sql,
    paramsText: JSON.stringify(d.params_schema, null, 2),
  }
}

function editToPatch(form: Record<string, unknown>): SqlTemplatePatchReq | null {
  const params = parseParamsSchema(form.paramsText)
  if (params === null) return null
  return {
    name: String(form.name),
    owner: form.owner ? String(form.owner) : null,
    sql: String(form.sql),
    params_schema: params,
  }
}
</script>
