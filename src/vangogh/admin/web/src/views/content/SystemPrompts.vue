<template>
  <AssetCrudPage
    title="系统提示词"
    storage-key="system_prompt"
    create-title="新建系统提示词"
    :create-width="780"
    detail-title-prefix="系统提示词"
    drawer-size="62%"
    :api="systemPromptsApi"
    :archived="archived"
    active-path="/content/system-prompts"
    archived-path="/content/system-prompts/archived"
    :form-init="formInit"
    :form-to-create="formToCreate"
    :detail-to-edit="detailToEdit"
    :edit-to-patch="editToPatch"
    :validate-create="validate"
  >
    <template #create-form="{ form }">
      <el-form-item label="code"><el-input v-model="form.code" /></el-form-item>
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="content">
        <MarkdownEditor v-model="form.content" :min-rows="14" :max-rows="30" />
      </el-form-item>
    </template>

    <template #detail-view="{ detail }">
      <el-descriptions-item label="名称">{{ detail.name }}</el-descriptions-item>
      <el-descriptions-item label="content">
        <MarkdownView :value="detail.content" />
      </el-descriptions-item>
    </template>

    <template #detail-edit="{ form }">
      <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="content">
        <MarkdownEditor v-model="form.content" :min-rows="16" :max-rows="34" />
      </el-form-item>
    </template>
  </AssetCrudPage>
</template>

<script setup lang="ts">
import AssetCrudPage from '../../components/AssetCrudPage.vue'
import MarkdownEditor from '../../components/MarkdownEditor.vue'
import MarkdownView from '../../components/MarkdownView.vue'
import {
  systemPromptsApi,
  type SystemPromptDetail,
  type SystemPromptPatchReq,
  type SystemPromptReq,
} from '../../api/content'

defineProps<{ archived?: boolean }>()

function formInit() {
  return { code: '', name: '', content: '' }
}

function validate(form: Record<string, unknown>): string | null {
  if (!form.code || !form.name || !form.content) return 'code/名称/content 必填'
  return null
}

function formToCreate(form: Record<string, unknown>): SystemPromptReq {
  return {
    code: String(form.code),
    name: String(form.name),
    content: String(form.content),
  }
}

function detailToEdit(d: SystemPromptDetail) {
  return { name: d.name, content: d.content }
}

function editToPatch(form: Record<string, unknown>): SystemPromptPatchReq {
  return {
    name: String(form.name),
    content: String(form.content),
  }
}
</script>
