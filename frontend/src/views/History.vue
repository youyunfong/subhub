<script setup>
// 移除历史页：removals 表（name/removed_at/reason/fail_count/last_latency）。
import { computed, onMounted, ref } from "vue";
import {
  NButton,
  NCard,
  NDataTable,
  NEmpty,
  NTag,
  useMessage,
} from "naive-ui";
import { api } from "../api.js";
import { t } from "../i18n.js";

const message = useMessage();
const removals = ref([]);
const loading = ref(false);
const loaded = ref(false);

function fmtTime(ts) {
  return ts ? new Date(ts * 1000).toLocaleString() : t("history.never");
}

// reason 是后端写入的 JSON dict：{"manual": true} 或
// {"last_checkup": ts, "consecutive_fails": n}
function reasonText(row) {
  const reason = row.reason || {};
  if (reason && reason.manual) return t("history.manual");
  if (reason && typeof reason.consecutive_fails === "number") {
    return t("history.reasonDetail", { fails: reason.consecutive_fails });
  }
  return t("history.checkup");
}

function reasonTagType(row) {
  const reason = row.reason || {};
  if (reason && reason.manual) return "warning";
  return "error";
}

const columns = computed(() => [
  { title: t("history.cols.name"), key: "name", ellipsis: { tooltip: true } },
  { title: t("history.cols.removedAt"), key: "removed_at", width: 180, render: (row) => fmtTime(row.removed_at) },
  {
    title: t("history.cols.reason"),
    key: "reason",
    width: 200,
    render: (row) =>
      row ? reasonText(row) : "",
  },
  {
    title: t("history.cols.failCount"),
    key: "fail_count",
    width: 130,
    render: (row) => (row.fail_count == null ? t("history.never") : row.fail_count),
  },
  {
    title: t("history.cols.lastLatency"),
    key: "last_latency_ms",
    width: 120,
    render: (row) =>
      row.last_latency_ms == null
        ? t("history.never")
        : t("integrate.latencyMs", { ms: row.last_latency_ms }),
  },
]);

async function load() {
  loading.value = true;
  try {
    const data = await api.getRemovals();
    removals.value = data.removals || [];
    loaded.value = true;
  } catch (e) {
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    loading.value = false;
  }
}

onMounted(load);
</script>

<template>
  <div class="page">
    <h2 class="page-title">{{ t('history.title') }}</h2>
    <p class="page-subtitle">{{ t('history.subtitle') }}</p>

    <n-card size="small">
      <template #header>
        <n-space align="center">
          <n-tag v-if="removals.length" size="small">{{ removals.length }}</n-tag>
          <span>{{ t('history.title') }}</span>
        </n-space>
      </template>
      <template #header-extra>
        <n-button size="small" :loading="loading" @click="load">
          {{ t('history.refresh') }}
        </n-button>
      </template>
      <n-empty
        v-if="loaded && !removals.length"
        :description="t('history.empty')"
        style="padding: 32px 0"
      />
      <n-data-table
        v-else
        :columns="columns"
        :data="removals"
        :row-key="(row) => row.fingerprint + row.removed_at"
        :loading="loading"
        size="small"
        :max-height="560"
      />
    </n-card>
  </div>
</template>
