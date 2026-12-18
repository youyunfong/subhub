<script setup>
// 首页：主文件概览 + 有效节点/地区/延迟统计 + 疑似公共节点标记。
import { computed, h, onMounted, onUnmounted, ref } from "vue";
import {
  NAlert,
  NButton,
  NCard,
  NDataTable,
  NEmpty,
  NGrid,
  NGridItem,
  NProgress,
  NSpace,
  NTag,
  useMessage,
} from "naive-ui";
import { api } from "../api.js";
import { t } from "../i18n.js";

const emit = defineEmits(["navigate"]);
const message = useMessage();

const data = ref(null);
const loading = ref(false);
const errorMsg = ref("");
const now = ref(Date.now());
let timer = null;

function fmtAgo(ts) {
  if (!ts) return t("home.neverChecked");
  const diff = Math.max(0, now.value / 1000 - ts);
  if (diff < 60) return t("home.justNow");
  if (diff < 3600) return t("home.minutesAgo", { n: Math.floor(diff / 60) });
  if (diff < 86400) return t("home.hoursAgo", { n: Math.floor(diff / 3600) });
  return t("home.daysAgo", { n: Math.floor(diff / 86400) });
}

function fmtTime(ts) {
  return ts ? new Date(ts * 1000).toLocaleString() : "—";
}

async function load() {
  loading.value = true;
  errorMsg.value = "";
  try {
    data.value = await api.getHome();
  } catch (e) {
    errorMsg.value = `${t("home.loadFailed")}: ${e.message}`;
    message.error(errorMsg.value);
  } finally {
    loading.value = false;
  }
}

function goOutput() {
  emit("navigate", "output");
}

onMounted(() => {
  load();
  timer = setInterval(() => {
    now.value = Date.now();
  }, 30000);
});
onUnmounted(() => timer && clearInterval(timer));

const file = computed(() => data.value?.main_file || {});
const summary = computed(() => data.value?.summary || {});
const regions = computed(() => data.value?.regions || []);
const nodes = computed(() => data.value?.nodes || []);

function statusOf(row) {
  if (row.valid) return "valid";
  if (row.fail_streak > 0) return "dead";
  return "unchecked";
}

const columns = computed(() => [
  { title: t("home.cols.name"), key: "name", ellipsis: { tooltip: true } },
  { title: t("home.cols.region"), key: "region", width: 130 },
  {
    title: t("home.cols.latency"),
    key: "avg_latency_ms",
    width: 100,
    render: (row) =>
      row.avg_latency_ms == null
        ? t("home.latencyNever")
        : t("integrate.latencyMs", { ms: row.avg_latency_ms }),
  },
  {
    title: t("home.cols.status"),
    key: "valid",
    width: 90,
    render(row) {
      const key = statusOf(row);
      const type = key === "valid" ? "success" : key === "dead" ? "error" : "default";
      return h(
        NTag,
        { size: "small", bordered: false, type },
        { default: () => t(`home.status.${key}`) }
      );
    },
  },
  {
    title: t("home.cols.flag"),
    key: "suspected_public",
    width: 180,
    render(row) {
      if (!row.suspected_public) return "—";
      return h("span", { title: row.public_signals.join(", ") }, [
        h(
          NTag,
          { size: "small", bordered: false, type: "warning" },
          { default: () => t("home.suspectedTag") }
        ),
        h("span", { class: "flag-signal" }, ` ${row.public_signals.join(" / ")}`),
      ]);
    },
  },
]);
</script>

<template>
  <div class="page">
    <div class="page-head">
      <p class="page-subtitle">{{ t('home.subtitle') }}</p>
      <n-button size="small" :loading="loading" @click="load">
        {{ t('home.refresh') }}
      </n-button>
    </div>

    <n-alert v-if="errorMsg" type="error" style="margin-bottom: 16px">
      {{ errorMsg }}
    </n-alert>

    <template v-if="data">
      <!-- 主文件 -->
      <n-card size="small">
        <div class="file-top">
          <div class="file-title">
            <span class="file-label">{{ t('home.mainFile') }}</span>
            <template v-if="file.exists">
              <span class="file-name">{{ file.filename }}</span>
              <n-tag size="small" type="success" :bordered="false">Clash YAML</n-tag>
              <n-tag size="small" type="success" :bordered="false">
                {{ t('home.updated', { ago: fmtAgo(file.updated_at) }) }}
              </n-tag>
            </template>
            <n-tag v-else size="small" type="warning" :bordered="false">
              {{ t('home.notGenerated') }}
            </n-tag>
          </div>
          <n-space align="center" size="small">
            <n-tag v-if="file.exists && file.node_count != null" size="small">
              {{ t('home.fileNodes', { n: file.node_count }) }}
            </n-tag>
            <n-button size="small" type="primary" @click="goOutput">
              {{ t('home.goExport') }}
            </n-button>
          </n-space>
        </div>

        <template v-if="file.exists">
          <div class="file-meta">
            <span class="mono file-path">{{ file.path }}</span>
            <span class="meta-time">
              {{ t('home.updatedAt', { time: fmtTime(file.updated_at) }) }}
            </span>
          </div>
        </template>
        <n-alert v-else type="info" :show-icon="false" style="margin-top: 10px">
          {{ t('home.noFileHint') }}
        </n-alert>
      </n-card>

      <!-- 概要指标 -->
      <n-grid :cols="4" :x-gap="14" :y-gap="14" responsive="screen" item-responsive style="margin-top: 16px">
        <n-grid-item span="4 s:2 m:1">
          <n-card size="small">
            <div class="metric-label">{{ t('home.validNodes') }}</div>
            <div class="metric-value">
              {{ summary.valid }}<span class="metric-sub"> / {{ summary.total }}</span>
            </div>
            <div class="metric-hint">{{ t('home.validHint', { total: summary.total }) }}</div>
          </n-card>
        </n-grid-item>
        <n-grid-item span="4 s:2 m:1">
          <n-card size="small">
            <div class="metric-label">{{ t('home.avgLatency') }}</div>
            <div class="metric-value">
              {{ summary.avg_latency_ms ?? '—' }}
              <span v-if="summary.avg_latency_ms != null" class="metric-sub"> ms</span>
            </div>
            <div class="metric-hint">
              {{ summary.fastest
                ? t('home.fastestHint', { name: summary.fastest.name, ms: summary.fastest.latency_ms })
                : t('home.latencyNever') }}
            </div>
          </n-card>
        </n-grid-item>
        <n-grid-item span="4 s:2 m:1">
          <n-card size="small">
            <div class="metric-label">{{ t('home.regions') }}</div>
            <div class="metric-value">{{ summary.regions }}</div>
            <div class="metric-hint">{{ t('home.regionsHint') }}</div>
          </n-card>
        </n-grid-item>
        <n-grid-item span="4 s:2 m:1">
          <n-card size="small">
            <div class="metric-label">{{ t('home.suspectedPublic') }}</div>
            <div class="metric-value">{{ summary.suspected_public }}</div>
            <div class="metric-hint">{{ t('home.suspectedHint') }}</div>
          </n-card>
        </n-grid-item>
      </n-grid>

      <!-- 地区分布 -->
      <n-card size="small" :title="t('home.regionTitle')" style="margin-top: 16px">
        <div v-if="regions.length" class="region-grid">
          <div v-for="r in regions" :key="r.region" class="region-item">
            <div class="region-top">
              <span class="region-name">{{ r.region }}</span>
              <span class="region-meta">
                {{ t('home.regionMeta', { valid: r.valid, total: r.total }) }}
              </span>
            </div>
            <div class="region-latency">
              {{ t('home.regionAvg', {
                latency: r.avg_latency_ms != null
                  ? t('integrate.latencyMs', { ms: r.avg_latency_ms })
                  : t('home.latencyNever')
              }) }}
            </div>
            <n-progress
              type="line"
              :percentage="r.total ? Math.round((r.valid / r.total) * 100) : 0"
              :height="6"
              :show-indicator="false"
            />
          </div>
        </div>
        <n-empty v-else :description="t('home.regionEmpty')" />
      </n-card>

      <!-- 节点速度与标记 -->
      <n-card size="small" :title="t('home.speedTitle')" style="margin-top: 16px">
        <n-empty v-if="!nodes.length" :description="t('home.emptyNodes')" style="padding: 24px 0" />
        <n-data-table
          v-else
          :columns="columns"
          :data="nodes"
          :row-key="(row) => row.fingerprint"
          size="small"
          :max-height="360"
        />
      </n-card>
    </template>
  </div>
</template>

<style scoped>
.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.page-head .page-subtitle {
  margin-bottom: 16px;
}
.file-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.file-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.file-label {
  font-size: 12px;
  color: #98a2b3;
  letter-spacing: 0.4px;
}
.file-name {
  font-size: 16px;
  font-weight: 600;
  color: #1f2329;
}
.file-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-top: 8px;
  color: #667085;
  font-size: 12px;
}
.file-path {
  font-size: 12px;
  word-break: break-all;
}
.meta-time {
  color: #98a2b3;
}
.metric-label {
  font-size: 12px;
  color: #667085;
  margin-bottom: 6px;
}
.metric-value {
  font-size: 26px;
  font-weight: 600;
  color: #1f2329;
  line-height: 1.15;
}
.metric-sub {
  font-size: 13px;
  font-weight: 400;
  color: #98a2b3;
}
.metric-hint {
  margin-top: 6px;
  font-size: 12px;
  color: #98a2b3;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.region-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 12px;
}
.region-item {
  border: 1px solid #eef0f3;
  border-radius: 10px;
  padding: 12px 14px;
  background: #fbfcfd;
}
.region-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}
.region-name {
  font-weight: 600;
  color: #1f2329;
  font-size: 14px;
}
.region-meta {
  font-size: 12px;
  color: #667085;
}
.region-latency {
  font-size: 12px;
  color: #475467;
  margin-bottom: 8px;
}
.flag-signal {
  font-size: 11px;
  color: #b54708;
}
</style>
