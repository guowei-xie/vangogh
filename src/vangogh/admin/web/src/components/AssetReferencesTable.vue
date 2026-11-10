<template>
  <p v-if="!references.length" style="color: #909399">尚未被任何发布中或 Pin 中的角色包版本引用</p>
  <el-table v-else :data="references" border size="small">
    <el-table-column prop="role_pack_code" label="角色包" />
    <el-table-column prop="role_pack_name" label="名称" />
    <el-table-column prop="version" label="版本" width="120" />
    <el-table-column prop="status" label="版本状态" width="120" />
    <el-table-column label="" width="80">
      <template #default="{ row }">
        <el-button link type="primary" @click="emit('navigate', row.role_pack_code)">
          查看
        </el-button>
      </template>
    </el-table-column>
  </el-table>
</template>

<script setup lang="ts">
import type { ReferenceItem } from '../api/content'

defineProps<{ references: ReferenceItem[] }>()
const emit = defineEmits<{ (e: 'navigate', code: string): void }>()
</script>
