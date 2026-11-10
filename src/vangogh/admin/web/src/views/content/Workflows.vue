<template>
  <AssetCrudPage
    title="工作流"
    storage-key="workflow"
    create-title="新建工作流"
    :create-width="800"
    detail-title-prefix="工作流"
    drawer-size="64%"
    :api="workflowsApi"
    :archived="archived"
    active-path="/content/workflows"
    archived-path="/content/workflows/archived"
    :form-init="formInit"
    :form-to-create="formToCreate"
    :detail-to-edit="detailToEdit"
    :edit-to-patch="editToPatch"
    :validate-create="validate"
  >
    <template #create-form="{ form }">
      <el-form-item label="code"><el-input v-model="form.code" /></el-form-item>
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="workflow_md">
        <MarkdownEditor v-model="form.workflow_md" :min-rows="14" :max-rows="30" />
      </el-form-item>
      <el-form-item label="contract">
        <PlainTextarea v-model="form.contractText" :min-rows="8" :max-rows="18" />
      </el-form-item>
      <el-form-item label="依赖声明">
        <ContractRefPicker v-model="form.contractText" />
      </el-form-item>
    </template>

    <template #detail-view="{ detail }">
      <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
      <el-descriptions-item label="workflow_md">
        <MarkdownView :value="detail.workflow_md" />
      </el-descriptions-item>
      <el-descriptions-item label="依赖声明">
        <ContractRefPicker :contract="detail.contract" readonly />
      </el-descriptions-item>
      <el-descriptions-item label="contract">
        <CodeBlock
          :value="JSON.stringify(detail.contract, null, 2)"
          language="json"
          height="200px"
        />
      </el-descriptions-item>
    </template>

    <template #detail-edit="{ form }">
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="workflow_md">
        <MarkdownEditor v-model="form.workflow_md" :min-rows="16" :max-rows="32" />
      </el-form-item>
      <el-form-item label="contract">
        <PlainTextarea v-model="form.contractText" :min-rows="8" :max-rows="20" />
      </el-form-item>
      <el-form-item label="依赖声明">
        <ContractRefPicker v-model="form.contractText" />
      </el-form-item>
    </template>
  </AssetCrudPage>
</template>

<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { parseJsonObject } from '../../utils/jsonObject'
import AssetCrudPage from '../../components/AssetCrudPage.vue'
import PlainTextarea from '../../components/PlainTextarea.vue'
import CodeBlock from '../../components/CodeBlock.vue'
import ContractRefPicker from '../../components/ContractRefPicker.vue'
import MarkdownEditor from '../../components/MarkdownEditor.vue'
import MarkdownView from '../../components/MarkdownView.vue'
import {
  workflowsApi,
  type WorkflowDetail,
  type WorkflowPatchReq,
  type WorkflowReq,
} from '../../api/content'

defineProps<{ archived?: boolean }>()

function parseContract(text: unknown): Record<string, unknown> | null {
  try {
    return parseJsonObject(text)
  } catch (e) {
    ElMessage.error(`contract 解析失败：${(e as Error).message}`)
    return null
  }
}

function formInit() {
  return { code: '', name: '', workflow_md: '', contractText: '{}' }
}

function validate(form: Record<string, unknown>): string | null {
  if (!form.code || !form.name || !form.workflow_md) return 'code/名称/workflow_md 必填'
  return null
}

function formToCreate(form: Record<string, unknown>): WorkflowReq | null {
  const contract = parseContract(form.contractText)
  if (contract === null) return null
  return {
    code: String(form.code),
    name: String(form.name),
    workflow_md: String(form.workflow_md),
    contract,
  }
}

function detailToEdit(d: WorkflowDetail) {
  return {
    name: d.name,
    workflow_md: d.workflow_md,
    contractText: JSON.stringify(d.contract, null, 2),
  }
}

function editToPatch(form: Record<string, unknown>): WorkflowPatchReq | null {
  const contract = parseContract(form.contractText)
  if (contract === null) return null
  return {
    name: String(form.name),
    workflow_md: String(form.workflow_md),
    contract,
  }
}
</script>
