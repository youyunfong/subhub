<script setup>
// 导出页：三种格式卡片；导出成功显示完整路径 + 复制按钮。
import { ref } from "vue";
import {
  NButton,
  NCard,
  NGrid,
  NGridItem,
  NSpace,
  NTag,
  useMessage,
} from "naive-ui";
import { api } from "../api.js";
import { t } from "../i18n.js";

const message = useMessage();

const formats = [
  { key: "clash", title: "output.clashTitle", desc: "output.clashDesc", primary: true },
  { key: "base64", title: "output.base64Title", desc: "output.base64Desc", primary: false },
  { key: "singbox", title: "output.singboxTitle", desc: "output.singboxDesc", primary: false },
];

const busy = ref(""); // 当前导出中的 format key
const lastResult = ref(null); // {format, path, exported, skipped}

async function doExport(fmt) {
  busy.value = fmt.key;
  try {
    const data = await api.exportNodesAs(fmt.key);
    if (data.cancelled) {
      message.info(t("output.cancelled"));
      return;
    }
    lastResult.value = { format: fmt.key, ...data };
    message.success(
      t("output.exported", { exported: data.exported, skipped: data.skipped })
    );
  } catch (e) {
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    busy.value = "";
  }
}

async function copyPath() {
  const path = lastResult.value?.path;
  if (!path) return;
  try {
    await navigator.clipboard.writeText(path);
    message.success(t("output.copied"));
  } catch {
    // clipboard API 不可用时退回遗留接口
    try {
      const el = document.createElement("textarea");
      el.value = path;
      document.body.appendChild(el);
      el.select();
      document.execCommand("copy");
      document.body.removeChild(el);
      message.success(t("output.copied"));
    } catch {
      message.error(t("output.copyFailed"));
    }
  }
}
</script>

<template>
  <div class="page">
    <p class="page-subtitle">{{ t('output.subtitle') }}</p>

    <n-grid :cols="3" :x-gap="16" responsive="screen" item-responsive>
      <n-grid-item v-for="fmt in formats" :key="fmt.key" span="3 s:1">
        <n-card size="small" :title="t(fmt.title)">
          <p style="margin: 0 0 14px; opacity: 0.75; min-height: 40px">
            {{ t(fmt.desc) }}
          </p>
          <n-button
            :type="fmt.primary ? 'primary' : 'default'"
            size="small"
            :loading="busy === fmt.key"
            @click="doExport(fmt)"
          >
            {{ busy === fmt.key ? t('output.exporting') : t('output.export') }}
          </n-button>
        </n-card>
      </n-grid-item>
    </n-grid>

    <!-- 导出结果：完整路径 + 复制 -->
    <n-card
      v-if="lastResult"
      :title="t('output.fileAt')"
      size="small"
      style="margin-top: 16px"
    >
      <n-space vertical size="small">
        <n-space align="center" size="small">
          <n-tag :type="lastResult.exported > 0 ? 'success' : 'warning'">
            {{ t('output.exported', { exported: lastResult.exported, skipped: lastResult.skipped }) }}
          </n-tag>
        </n-space>
        <n-space align="center" size="small">
          <code class="mono">{{ lastResult.path }}</code>
          <n-button size="tiny" @click="copyPath">{{ t('output.copy') }}</n-button>
        </n-space>
      </n-space>
    </n-card>
  </div>
</template>
