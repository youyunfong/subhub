<script setup>
// 根组件：浅色主题 + 侧边导航 + 顶栏（页面标题/health 摘要/语言切换）。
// 视图切换用响应式变量而非 vue-router，保持依赖最小。
import { computed, h, onMounted, onUnmounted, ref, watch } from "vue";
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
  NIcon,
  NMessageProvider,
  NDialogProvider,
  zhCN,
  dateEnUS,
} from "naive-ui";
import { i18n, t, toggleLocale } from "./i18n.js";
import { api } from "./api.js";
import {
  HomeIcon,
  IntegrateIcon,
  LibraryIcon,
  OutputIcon,
  HistoryIcon,
} from "./icons.js";
import Home from "./views/Home.vue";
import Integrate from "./views/Integrate.vue";
import Library from "./views/Library.vue";
import Output from "./views/Output.vue";
import History from "./views/History.vue";

const view = ref("home");
const health = ref(null);
const healthError = ref("");
let healthTimer = null;

function renderIcon(icon) {
  return () => h(NIcon, null, { default: () => h(icon) });
}

const menuOptions = computed(() => [
  { label: t("nav.home"), key: "home", icon: renderIcon(HomeIcon) },
  { label: t("nav.integrate"), key: "integrate", icon: renderIcon(IntegrateIcon) },
  { label: t("nav.library"), key: "library", icon: renderIcon(LibraryIcon) },
  { label: t("nav.output"), key: "output", icon: renderIcon(OutputIcon) },
  { label: t("nav.history"), key: "history", icon: renderIcon(HistoryIcon) },
]);

const VIEW_TITLES = {
  home: "home.title",
  integrate: "integrate.title",
  library: "library.title",
  output: "output.title",
  history: "history.title",
};
const pageTitle = computed(() => t(VIEW_TITLES[view.value]));

// 浅色主题微调：绿色强调色 + 圆角卡片 + 白色侧边栏。
const themeOverrides = {
  common: {
    primaryColor: "#18a058",
    primaryColorHover: "#36ad6a",
    primaryColorPressed: "#0c7a43",
    primaryColorSuppl: "#36ad6a",
    borderRadius: "8px",
    fontSize: "14px",
    dividerColor: "#eceef2",
    borderColor: "#e4e7ec",
    hoverColor: "#f3f5f7",
    cardColor: "#ffffff",
    modalColor: "#ffffff",
    popoverColor: "#ffffff",
  },
  Card: {
    borderRadius: "12px",
    borderColor: "#e9edf2",
    boxShadow: "0 1px 2px rgba(16, 24, 40, 0.04)",
    paddingSmall: "16px 18px 16px",
    titleFontSizeSmall: "15px",
    titleFontWeight: 600,
  },
  Menu: {
    borderRadius: "8px",
    itemHeight: "42px",
    itemColorHover: "#f2f5f8",
    itemColorActive: "rgba(24, 160, 88, 0.10)",
    itemColorActiveHover: "rgba(24, 160, 88, 0.14)",
    itemTextColor: "rgb(71, 84, 103)",
    itemTextColorHover: "rgb(31, 34, 37)",
    itemTextColorActive: "#18a058",
    itemTextColorActiveHover: "#18a058",
    itemIconColor: "rgb(102, 112, 133)",
    itemIconColorHover: "rgb(31, 34, 37)",
    itemIconColorActive: "#18a058",
    itemIconColorActiveHover: "#18a058",
  },
  Layout: {
    color: "#f5f6f8",
    headerColor: "#ffffff",
    headerBorderColor: "#e9edf2",
    siderColor: "#ffffff",
    siderBorderColor: "#e9edf2",
  },
};

// naive-ui 组件语言包跟随当前 locale
const naiveLocale = computed(() => (i18n.locale === "zh" ? zhCN : dateEnUS));

const viewComponents = {
  home: Home,
  integrate: Integrate,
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

function onNavigate(target) {
  if (viewComponents[target]) view.value = target;
}
</script>

<template>
  <n-config-provider :theme-overrides="themeOverrides" :locale="naiveLocale" style="height: 100vh">
    <n-global-style />
    <n-message-provider>
      <n-dialog-provider>
        <n-layout has-sider style="height: 100vh">
          <n-layout-sider bordered content-style="padding: 18px 12px;" :width="208">
            <div class="brand">
              <span class="brand-mark"><IntegrateIcon /></span>
              <span class="brand-name">NodeSift</span>
            </div>
            <n-menu v-model:value="view" :options="menuOptions" />
          </n-layout-sider>
          <n-layout>
            <n-layout-header bordered class="topbar">
              <span class="topbar-title">{{ pageTitle }}</span>
              <n-space align="center" size="small" :wrap="false">
                <template v-if="health">
                  <n-tag size="small" round :bordered="false">
                    {{ t('topbar.healthNodes') }}: {{ health.node_count }}
                  </n-tag>
                  <n-tag
                    size="small"
                    round
                    :bordered="false"
                    :type="health.overdue ? 'warning' : 'success'"
                  >
                    {{ t('topbar.healthLastCheckup') }}: {{ lastCheckupText }}
                    <template v-if="health.overdue"> · {{ t('topbar.healthOverdue') }}</template>
                  </n-tag>
                </template>
                <n-tag v-else-if="healthError" size="small" type="error" :bordered="false">
                  {{ t('common.networkError') }}
                </n-tag>
                <n-button size="small" secondary @click="toggleLocale()">
                  {{ t('topbar.langButton') }}
                </n-button>
              </n-space>
            </n-layout-header>
            <n-layout-content class="main-content" content-style="padding: 0;">
              <transition name="fade" mode="out-in">
                <component
                  :is="viewComponents[view]"
                  :key="view"
                  @library-changed="onLibraryChanged"
                  @navigate="onNavigate"
                />
              </transition>
            </n-layout-content>
          </n-layout>
        </n-layout>
      </n-dialog-provider>
    </n-message-provider>
  </n-config-provider>
</template>

<style scoped>
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 10px 18px;
}
.brand-mark {
  width: 30px;
  height: 30px;
  border-radius: 9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  background: linear-gradient(135deg, #18a058 0%, #2bb673 55%, #56c596 100%);
  box-shadow: 0 4px 10px rgba(24, 160, 88, 0.25);
}
.brand-mark :deep(svg) {
  width: 17px;
  height: 17px;
}
.brand-name {
  font-size: 19px;
  font-weight: 700;
  letter-spacing: 0.2px;
  color: #1f2329;
}
.topbar {
  height: 56px;
  padding: 0 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.topbar-title {
  font-size: 16px;
  font-weight: 600;
  color: #1f2329;
}
.main-content {
  background: #f5f6f8;
  min-height: calc(100vh - 56px);
}
</style>
