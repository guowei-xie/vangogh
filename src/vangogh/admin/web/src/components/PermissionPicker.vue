<template>
  <div class="perm-picker">
    <div v-if="loading" class="hint">加载权限列表…</div>
    <el-collapse v-else v-model="openGroups">
      <el-collapse-item
        v-for="g in groups"
        :key="g.module"
        :name="g.module"
      >
        <template #title>
          <span class="group-title">{{ g.module_label_cn }}</span>
          <el-button
            link
            size="small"
            class="group-action"
            :disabled="disabled"
            @click.stop="selectAll(g)"
          >
            全选
          </el-button>
          <el-button
            link
            size="small"
            class="group-action"
            :disabled="disabled"
            @click.stop="clearGroup(g)"
          >
            全不选
          </el-button>
          <span class="group-count">
            {{ countSelected(g) }} / {{ g.permissions.length }}
          </span>
        </template>
        <div class="perm-list">
          <el-checkbox
            v-for="p in g.permissions"
            :key="p.code"
            :model-value="value.includes(p.code)"
            :disabled="disabled"
            @change="(v: any) => togglePerm(p.code, !!v)"
          >
            <span class="perm-label">
              {{ p.label_cn }}
              <code class="perm-code">{{ p.code }}</code>
            </span>
          </el-checkbox>
        </div>
      </el-collapse-item>
    </el-collapse>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { permissionsApi, type PermissionGroup } from '../api/permissions'

const props = defineProps<{
  modelValue: string[]
  disabled?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string[]): void }>()

const groups = ref<PermissionGroup[]>([])
const loading = ref(true)
const openGroups = ref<string[]>([])

const value = computed({
  get: () => props.modelValue,
  set: (v: string[]) => emit('update:modelValue', v),
})

function togglePerm(code: string, checked: boolean) {
  const set = new Set(value.value)
  if (checked) set.add(code)
  else set.delete(code)
  value.value = Array.from(set)
}

function selectAll(g: PermissionGroup) {
  const set = new Set(value.value)
  for (const p of g.permissions) set.add(p.code)
  value.value = Array.from(set)
}

function clearGroup(g: PermissionGroup) {
  const codes = new Set(g.permissions.map((p) => p.code))
  value.value = value.value.filter((c) => !codes.has(c))
}

function countSelected(g: PermissionGroup) {
  return g.permissions.filter((p) => value.value.includes(p.code)).length
}

onMounted(async () => {
  try {
    const resp = await permissionsApi.get()
    groups.value = resp.groups
    // 默认展开全部模块，方便快速勾选
    openGroups.value = resp.groups.map((g) => g.module)
  } finally {
    loading.value = false
  }
})
</script>

<style scoped>
.perm-picker {
  border: 1px solid var(--el-border-color-light);
  border-radius: 4px;
}
.hint {
  padding: 12px;
  color: var(--ht-text-muted);
}
.group-title {
  font-weight: 600;
  margin-right: 12px;
}
.group-action {
  margin-right: 4px;
}
.group-count {
  margin-left: auto;
  color: var(--ht-text-muted);
  font-size: var(--ht-font-size-xs);
}
.perm-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 16px;
  padding: 4px 8px 8px;
}
.perm-label {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
}
.perm-code {
  font-size: var(--ht-font-size-xs);
  color: var(--ht-text-muted);
}
</style>
