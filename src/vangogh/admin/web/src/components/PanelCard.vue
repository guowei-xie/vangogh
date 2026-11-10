<template>
  <el-card shadow="never" class="panel-card">
    <template #header>
      <div class="panel-head">
        <div class="panel-head__main">
          <span class="panel-title">{{ title }}</span>
          <el-tooltip v-if="hint" :content="hint" placement="top">
            <el-icon class="panel-hint-icon"><InfoFilled /></el-icon>
          </el-tooltip>
          <!-- 板块头如实标注这块数据到底吃了哪些筛选。旧版做不到这件事，于是
               「切了来源但这个 Tab 不变」只能靠运营自己猜。 -->
          <el-tag v-if="fixedNote" size="small" type="info" effect="plain">固定口径</el-tag>
        </div>
        <div class="panel-head__extra">
          <span v-if="fixedNote" class="text-muted">{{ fixedNote }}</span>
          <slot name="extra" />
        </div>
      </div>
    </template>

    <div v-if="state === 'loading'" v-loading="true" class="panel-placeholder" />

    <div v-else-if="state === 'forbidden'" class="panel-placeholder text-muted">
      {{ reason || '没有查看权限' }}
    </div>

    <div v-else-if="state === 'error'" class="panel-placeholder">
      <el-result icon="warning" title="加载失败" :sub-title="errorHint">
        <template #extra>
          <el-button size="small" @click="$emit('retry')">重试</el-button>
        </template>
      </el-result>
    </div>

    <div v-else-if="state === 'empty'" class="panel-placeholder text-muted">
      {{ emptyText }}
    </div>

    <!-- state === 'ok' 才渲染内容：判空是板块的职责，不是图表的。
         EChart 因此一行不用改，空的时候它根本不会 mount。 -->
    <slot v-else />
  </el-card>
</template>

<script setup lang="ts">
import { InfoFilled } from '@element-plus/icons-vue'

import type { PanelState } from '../composables/usePanelState'

withDefaults(
  defineProps<{
    title: string
    state: PanelState
    hint?: string
    /** 不随筛选变化的板块在这里说明原因（如「固定看最近 4 周」） */
    fixedNote?: string
    /** 空态文案。说清楚为什么空 + 下一步去哪，不写「暂无数据」 */
    emptyText?: string
    errorHint?: string
    reason?: string
  }>(),
  {
    emptyText: '所选时间窗内没有相关记录',
    errorHint: '接口没有返回数据，可稍后重试',
  },
)

defineEmits<{ retry: [] }>()
</script>

<style scoped>
/* 标题、说明文字用 styles/components.css 的共享类与 tokens.css 的变量：
   那个文件的注释原话是「这几个类此前在每个 Tab 的 style scoped 里各抄一份，
   调一次标题字重要改四个文件」。写死 #909399 还有个额外代价——它不是 token 的
   灰，换主题时不跟随。 */
.panel-card {
  margin-bottom: 12px;
}
.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.panel-head__main,
.panel-head__extra {
  display: flex;
  align-items: center;
  gap: 8px;
}
.panel-hint-icon {
  color: var(--ht-text-muted);
  cursor: help;
}
.panel-placeholder {
  min-height: 120px;
  display: flex;
  align-items: center;
  justify-content: center;
}
</style>
