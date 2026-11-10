<template>
  <AssetCrudPage
    title="方法论"
    storage-key="method"
    create-title="新建方法"
    :create-width="720"
    detail-title-prefix="方法详情"
    drawer-size="56%"
    :api="methodsApi"
    :archived="archived"
    active-path="/content/methods"
    archived-path="/content/methods/archived"
    :form-init="formInit"
    :form-to-create="formToCreate"
    :detail-to-edit="detailToEdit"
    :edit-to-patch="editToPatch"
    :validate-create="validate"
  >
    <template #create-form="{ form }">
      <el-form-item label="code"><el-input v-model="form.code" /></el-form-item>
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="description">
        <MarkdownEditor v-model="form.description" :min-rows="10" :max-rows="24" />
      </el-form-item>
      <el-form-item label="推荐依赖">
        <el-input
          v-model="form.script_recommended_deps"
          placeholder="例如：matplotlib, pandas（仅作 methods.md 提示，不做校验）"
        />
      </el-form-item>
      <el-form-item label="代码示例">
        <PlainTextarea v-model="form.script_example" :min-rows="10" :max-rows="22" />
      </el-form-item>
      <el-form-item label="params_schema">
        <PlainTextarea v-model="form.paramsText" :min-rows="6" :max-rows="16" />
      </el-form-item>
    </template>

    <template #detail-view="{ detail }">
      <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
      <el-descriptions-item label="description">
        <MarkdownView :value="detail.description" />
      </el-descriptions-item>
      <el-descriptions-item label="推荐依赖">
        {{ detail.script_recommended_deps || '（未填）' }}
      </el-descriptions-item>
      <el-descriptions-item label="代码示例">
        <CodeBlock
          v-if="detail.script_example"
          :value="detail.script_example"
          language="python"
          height="320px"
        />
        <span v-else style="color: var(--ht-text-muted)">（未填）</span>
      </el-descriptions-item>
      <el-descriptions-item label="params_schema">
        <CodeBlock
          :value="JSON.stringify(detail.params_schema ?? [], null, 2)"
          language="json"
          height="180px"
        />
      </el-descriptions-item>
    </template>

    <template #detail-edit="{ form }">
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="description">
        <MarkdownEditor v-model="form.description" :min-rows="12" :max-rows="28" />
      </el-form-item>
      <el-form-item label="推荐依赖">
        <el-input v-model="form.script_recommended_deps" placeholder="例如：matplotlib, pandas" />
      </el-form-item>
      <el-form-item label="代码示例">
        <PlainTextarea v-model="form.script_example" :min-rows="12" :max-rows="26" />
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
import MarkdownEditor from '../../components/MarkdownEditor.vue'
import MarkdownView from '../../components/MarkdownView.vue'
import { parseParamsSchema } from '../../utils/paramsSchema'
import {
  methodsApi,
  type MethodDetail,
  type MethodPatchReq,
  type MethodReq,
} from '../../api/content'

defineProps<{ archived?: boolean }>()

function formInit() {
  return {
    code: '',
    name: '',
    description: '',
    script_example: '',
    script_recommended_deps: '',
    paramsText: '[]',
  }
}

function validate(form: Record<string, unknown>): string | null {
  if (!form.code || !form.name || !form.description) return 'code/名称/description 必填'
  return null
}

function formToCreate(form: Record<string, unknown>): MethodReq | null {
  const params = parseParamsSchema(form.paramsText)
  if (params === null) return null
  return {
    code: String(form.code),
    name: String(form.name),
    description: String(form.description),
    script_example: form.script_example ? String(form.script_example) : null,
    script_recommended_deps: form.script_recommended_deps
      ? String(form.script_recommended_deps)
      : null,
    params_schema: params,
  }
}

function detailToEdit(d: MethodDetail) {
  return {
    name: d.name,
    description: d.description,
    script_example: d.script_example ?? '',
    script_recommended_deps: d.script_recommended_deps ?? '',
    paramsText: JSON.stringify(d.params_schema ?? [], null, 2),
  }
}

function editToPatch(form: Record<string, unknown>): MethodPatchReq | null {
  const params = parseParamsSchema(form.paramsText)
  if (params === null) return null
  return {
    name: String(form.name),
    description: String(form.description),
    script_example: form.script_example ? String(form.script_example) : null,
    script_recommended_deps: form.script_recommended_deps
      ? String(form.script_recommended_deps)
      : null,
    params_schema: params,
  }
}
</script>
