<script setup>
// 根组件：暗色主题 + 侧边导航 + 顶栏（标题/语言切换/health 摘要）。
// 视图切换用响应式变量而非 vue-router，保持依赖最小。
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import {
  NConfigProvider,
  NGlobalStyle,
  NLayout,
  NLayoutSider,
  NLayoutHeader,
  NLayoutContent,
  NMenu,
  NButton,
  NTag,
  NSpace,
  darkTheme,
  zhCN,
  dateEnUS,
} from "naive-ui";
import { i18n, t, toggleLocale } from "./i18n.js";
import { api } from "./api.js";
import Integrate from "./views/Integrate.vue";
import Checkup from "./views/Checkup.vue";
import Library from "./views/Library.vue";
import Output from "./views/Output.vue";
import History from "./views/History.vue";

const view = ref("integrate");
const health = ref(null);
const healthError = ref("");
let healthTimer = null;

const menuOptions = computed(() => [
  { label: t("nav.integrate"), key: "integrate" },
  { label: t("nav.checkup"), key: "checkup" },
  { label: t("nav.library"), key: "library" },
  { label: t("nav.output"), key: "output" },
  { label: t("nav.history"), key: "history" },
]);

// naive-ui 组件语言包跟随当前 locale
const naiveLocale = computed(() => (i18n.locale === "zh" ? zhCN : dateEnUS));

const viewComponents = {
  integrate: Integrate,
  checkup: Checkup,
  library: Library,
  output: Output,
  history: History,
};

async function refreshHealth() {
  try {
    health.value = await api.getHealth();
    healthError.value = "";
  } catch (e) {
    healthError.value = e.message || String(e);
  }
}

function fmtTime(ts) {
  if (!ts) return t("topbar.healthNever");
  return new Date(ts * 1000).toLocaleString();
}

const lastCheckupText = computed(() => {
  if (!health.value) return "";
  return fmtTime(health.value.last_checkup);
});

// 语言切换时刷新一次 health（保证时间格式随语言刷新）
watch(() => i18n.locale, () => {
  if (health.value) refreshHealth();
});

onMounted(() => {
  refreshHealth();
  healthTimer = setInterval(refreshHealth, 30000);
});
onUnmounted(() => healthTimer && clearInterval(healthTimer));

// 子视图通过事件通知库内容变化（入库/删除/体检移除后刷新摘要）
function onLibraryChanged() {
  refreshHealth();
}
</script>

<template>
  <n-config-provider :theme="darkTheme" :locale="naiveLocale" style="height: 100vh">
    <n-global-style />
    <n-layout has-sider style="height: 100vh">
      <n-layout-sider bordered content-style="padding: 12px 8px;" width="190">
        <div class="brand">SubHub</div>
        <n-menu v-model:value="view" :options="menuOptions" />
      </n-layout-sider>
      <n-layout>
        <n-layout-header
          bordered
          style="height: 52px; padding: 0 20px; display: flex; align-items: center; justify-content: space-between;"
        >
          <span class="topbar-title">SubHub</span>
          <n-space align="center" size="medium">
            <template v-if="health">
              <n-tag size="small" round>
                {{ t('topbar.healthNodes') }}: {{ health.node_count }}
              </n-tag>
              <n-tag size="small" round :type="health.overdue ? 'warning' : 'success'">
                {{ t('topbar.healthLastCheckup') }}: {{ lastCheckupText }}
                <template v-if="health.overdue"> · {{ t('topbar.healthOverdue') }}</template>
              </n-tag>
            </template>
            <n-tag v-else-if="healthError" size="small" type="error">
              {{ t('common.networkError') }}
            </n-tag>
            <n-button size="small" @click="toggleLocale()">
              {{ t('topbar.langButton') }}
            </n-button>
          </n-space>
        </n-layout-header>
        <n-layout-content content-style="height: calc(100vh - 52px); overflow: auto;">
          <component :is="viewComponents[view]" @library-changed="onLibraryChanged" />
        </n-layout-content>
      </n-layout>
    </n-layout>
  </n-config-provider>
</template>

<style scoped>
.brand {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: 1px;
  padding: 8px 12px 16px;
}
.topbar-title {
  font-weight: 600;
  opacity: 0.85;
}
</style>
