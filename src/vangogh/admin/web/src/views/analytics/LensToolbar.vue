<template>
  <div class="page-toolbar page-toolbar--actions-only">
    <div class="page-toolbar__actions">
      <el-radio-group v-model="state.preset" size="default" @change="onPresetChange">
        <el-radio-button label="today">今天</el-radio-button>
        <el-radio-button label="7">7 天</el-radio-button>
        <el-radio-button label="30">30 天</el-radio-button>
        <el-radio-button label="90">90 天</el-radio-button>
      </el-radio-group>
      <el-date-picker
        :model-value="state.range"
        type="datetimerange"
        value-format="YYYY-MM-DDTHH:mm:ss"
        start-placeholder="自定义起"
        end-placeholder="自定义止"
        style="width: 340px"
        @update:model-value="onRangeChange"
      />
      <el-select v-model="state.granularity" style="width: 92px">
        <el-option label="按天" value="day" />
        <el-option label="按周" value="week" />
      </el-select>

      <!-- 控件只在本视角真正接受该筛选时出现。旧版把四个来源、角色包下拉一股脑
           摆在所有 Tab 上，于是「数据应用 + 角色包」这种不成立的组合也能点出来。 -->
      <el-select
        v-if="shows('role_code')"
        v-model="state.roleCode"
        placeholder="全部角色包"
        clearable
        style="width: 176px"
      >
        <el-option v-for="p in rolePacks" :key="p.code" :label="p.name" :value="p.code" />
      </el-select>

      <el-select
        v-if="shows('app_code')"
        v-model="state.appCode"
        placeholder="全部应用"
        clearable
        filterable
        style="width: 200px"
      >
        <el-option v-for="a in dataApps" :key="a.code" :label="a.name || a.code" :value="a.code" />
      </el-select>

      <el-button :icon="Refresh" @click="$emit('refresh')">刷新</el-button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Refresh } from '@element-plus/icons-vue'

import type { FilterKey, LensFilterState } from './useLensFilters'

defineProps<{
  state: LensFilterState
  shows: (key: FilterKey) => boolean
  onPresetChange: () => void
  onRangeChange: (v: [string, string] | null) => void
  rolePacks?: Array<{ code: string; name: string }>
  dataApps?: Array<{ code: string; name: string | null }>
}>()

defineEmits<{ refresh: [] }>()
</script>
