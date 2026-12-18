<script setup>
// 整合页：粘贴 → 识别（/api/parse 预览）→ 测活（/api/probe-text，凭据留在
// 服务端 stash）→ 入库（/api/merge-text dry_run 预览 + 确认后真写库）。
import { computed, h, ref } from "vue";
import {
  NAlert,
  NButton,
  NCard,
  NCheckbox,
  NDataTable,
  NInput,
  NProgress,
  NSpace,
  NTag,
  useDialog,
  useMessage,
} from "naive-ui";
import { api, pollTask } from "../api.js";
import { t } from "../i18n.js";

const emit = defineEmits(["library-changed"]);
const message = useMessage();
const dialog = useDialog();

const text = ref("");
const parsing = ref(false);
const parseResult = ref(null); // /api/parse 响应
const phase = ref("input"); // input | recognized | probing | probed
const probing = ref(false);
const taskId = ref(null);
const progress = ref({ done: 0, total: 0, last_name: null });
const probeFailedMsg = ref("");
const results = ref([]); // done 后的逐节点结果
const selfCheckPassed = ref(true);
const onlyAlive = ref(true);
const merging = ref(false);
const mergeDone = ref(null); // apply 结果 {added, skipped, backup_path}

const kindTagType = {
  "clash-yaml": "success",
  "singbox-json": "info",
  "base64-subscription": "warning",
  "node-uri": "success",
  unknown: "error",
};

const verdictTagType = { stable: "success", flaky: "warning", dead: "error" };

// 入库来源：URL 下载来的用原 URL，否则记 paste
const source = computed(() => parseResult.value?.downloaded_from || "paste");

const progressPercent = computed(() => {
  const { done, total } = progress.value;
  return total > 0 ? Math.round((done / total) * 100) : 0;
});

const previewColumns = computed(() => [
  { title: t("integrate.previewCols")[0], key: "name", ellipsis: { tooltip: true } },
  { title: t("integrate.previewCols")[1], key: "type", width: 90 },
  { title: t("integrate.previewCols")[2], key: "server", ellipsis: { tooltip: true } },
  { title: t("integrate.previewCols")[3], key: "port", width: 80 },
]);

const resultColumns = computed(() => [
  { title: t("library.cols.name"), key: "name", ellipsis: { tooltip: true } },
  {
    title: t("integrate.verdictCol"),
    key: "verdict",
    width: 100,
    render(row) {
      return h(
        NTag,
        { size: "small", type: verdictTagType[row.verdict] || "default" },
        { default: () => t(`integrate.verdict.${row.verdict}`) || row.verdict }
      );
    },
  },
  {
    title: t("integrate.latencyCol"),
    key: "latency_ms",
    width: 110,
    render(row) {
      return row.latency_ms == null
        ? "—"
        : t("integrate.latencyMs", { ms: row.latency_ms });
    },
  },
  {
    title: t("integrate.attemptsCol"),
    key: "attempts",
    width: 110,
    render(row) {
      return h(
        "span",
        { class: "mono" },
        (row.attempts || [])
          .map((ok) => (ok ? "●" : "○"))
          .join(" ")
      );
    },
  },
]);

async function doParse() {
  if (!text.value.trim()) {
    message.warning(t("integrate.emptyInput"));
    return;
  }
  parsing.value = true;
  try {
    parseResult.value = await api.parse(text.value);
    phase.value = "recognized";
    results.value = [];
    mergeDone.value = null;
    if (parseResult.value.node_count === 0) {
      message.warning(parseResult.value.note || t("integrate.emptyInput"));
    } else {
      message.success(
        `${t("integrate.resultTitle")}: ${parseResult.value.kind} × ${parseResult.value.node_count}`
      );
    }
  } catch (e) {
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    parsing.value = false;
  }
}

async function doProbe() {
  probing.value = true;
  probeFailedMsg.value = "";
  phase.value = "probing";
  results.value = [];
  try {
    const started = await api.probeText(text.value, source.value);
    taskId.value = started.task_id;
    progress.value = { done: 0, total: started.node_count, last_name: null };
    const final = await pollTask(started.task_id, {
      onTick(snap) {
        progress.value = snap.progress || progress.value;
      },
    });
    if (final.status === "failed") {
      probeFailedMsg.value = final.error || t("integrate.probeFailed");
      phase.value = "recognized";
      message.error(probeFailedMsg.value);
      return;
    }
    results.value = final.report?.results || [];
    selfCheckPassed.value = !!final.report?.self_check_passed;
    phase.value = "probed";
  } catch (e) {
    probeFailedMsg.value = e.message;
    phase.value = "recognized";
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    probing.value = false;
  }
}

// 入库按钮：先 dry_run 拿准确 added/skipped，再弹确认框
async function doMergePreview() {
  merging.value = true;
  try {
    const prev = await api.mergeText(taskId.value, source.value, {
      onlyAlive: onlyAlive.value,
      dryRun: true,
    });
    merging.value = false;
    dialog.warning({
      title: t("integrate.confirmMergeTitle"),
      content: t("integrate.confirmMergeBody", {
        added: prev.added,
        skipped: prev.skipped,
      }),
      positiveText: t("integrate.confirm"),
      negativeText: t("integrate.cancel"),
      onPositiveClick: applyMerge,
    });
  } catch (e) {
    merging.value = false;
    message.error(`${t("common.error")}: ${e.message}`);
  }
}

async function applyMerge() {
  merging.value = true;
  try {
    const applied = await api.mergeText(taskId.value, source.value, {
      onlyAlive: onlyAlive.value,
    });
    mergeDone.value = applied;
    if (applied.added > 0) {
      message.success(
        t("integrate.mergeDone", {
          added: applied.added,
          skipped: applied.skipped,
          backup: applied.backup_path,
        })
      );
    } else {
      message.warning(t("integrate.mergeDoneNoBackup"));
    }
    emit("library-changed");
  } catch (e) {
    message.error(`${t("common.error")}: ${e.message}`);
  } finally {
    merging.value = false;
  }
}

function resetAll() {
  text.value = "";
  parseResult.value = null;
  phase.value = "input";
  results.value = [];
  mergeDone.value = null;
  taskId.value = null;
  progress.value = { done: 0, total: 0, last_name: null };
  probeFailedMsg.value = "";
}
</script>

<template>
  <div class="page">
    <h2 class="page-title">{{ t('integrate.title') }}</h2>
    <p class="page-subtitle">{{ t('integrate.subtitle') }}</p>

    <n-card size="small">
      <n-input
        v-model:value="text"
        type="textarea"
        :rows="10"
        :placeholder="t('integrate.placeholder')"
      />
      <n-space style="margin-top: 12px">
        <n-button type="primary" :loading="parsing" @click="doParse">
          {{ parsing ? t('integrate.recognizing') : t('integrate.recognize') }}
        </n-button>
        <n-button
          v-if="phase !== 'input'"
          quaternary
          @click="resetAll"
        >
          {{ t('integrate.reset') }}
        </n-button>
      </n-space>
    </n-card>

    <!-- 识别结果 -->
    <n-card
      v-if="parseResult"
      :title="t('integrate.resultTitle')"
      size="small"
      style="margin-top: 16px"
    >
      <n-space align="center" size="small" style="margin-bottom: 12px">
        <n-tag :type="kindTagType[parseResult.kind] || 'default'">
          {{ parseResult.kind }}
        </n-tag>
        <n-tag>{{ t('integrate.nodeCount') }}: {{ parseResult.node_count }}</n-tag>
        <n-tag v-if="parseResult.downloaded_from" type="info">
          {{ t('integrate.downloadedFrom') }}: {{ parseResult.downloaded_from }}
        </n-tag>
      </n-space>
      <n-alert
        v-if="parseResult.note"
        type="info"
        :show-icon="false"
        style="margin-bottom: 12px"
      >
        {{ t('integrate.note') }}: {{ parseResult.note }}
      </n-alert>
      <n-data-table
        v-if="parseResult.nodes_preview.length"
        :columns="previewColumns"
        :data="parseResult.nodes_preview"
        :row-key="(_, i) => i"
        size="small"
        :max-height="280"
      />
      <n-space style="margin-top: 16px">
        <n-button
          type="primary"
          :disabled="parseResult.node_count === 0 || probing"
          :loading="probing"
          @click="doProbe"
        >
          {{ probing ? t('integrate.probing') : (phase === 'probed' ? t('integrate.reProbe') : t('integrate.probe')) }}
        </n-button>
      </n-space>
    </n-card>

    <!-- 测活进度 -->
    <n-card
      v-if="phase === 'probing'"
      :title="t('integrate.progress')"
      size="small"
      style="margin-top: 16px"
    >
      <n-progress
        type="line"
        :percentage="progressPercent"
        processing
      />
      <p style="margin: 8px 0 0">
        {{ t('integrate.progressOf', { done: progress.done, total: progress.total }) }}
        <span v-if="progress.last_name" class="mono" style="opacity: 0.75">
          · {{ t('integrate.current', { name: progress.last_name }) }}
        </span>
      </p>
    </n-card>

    <!-- 测活结果 -->
    <n-card
      v-if="phase === 'probed' && results.length"
      :title="t('integrate.probeResultTitle')"
      size="small"
      style="margin-top: 16px"
    >
      <n-alert
        v-if="!selfCheckPassed"
        type="warning"
        style="margin-bottom: 12px"
      >
        {{ t('integrate.selfCheckWarn') }}
      </n-alert>
      <n-data-table
        :columns="resultColumns"
        :data="results"
        :row-key="(row) => row.name"
        size="small"
        :max-height="320"
      />
      <n-space align="center" style="margin-top: 16px">
        <n-button
          type="primary"
          :loading="merging"
          :disabled="!taskId"
          @click="doMergePreview"
        >
          {{ merging ? t('integrate.merging') : t('integrate.merge') }}
        </n-button>
        <n-checkbox v-model:checked="onlyAlive">
          {{ t('integrate.mergeOnlyAlive') }}
        </n-checkbox>
      </n-space>
    </n-card>

    <!-- 入库完成摘要 -->
    <n-card
      v-if="mergeDone"
      :title="t('integrate.mergePreviewTitle')"
      size="small"
      style="margin-top: 16px"
    >
      <n-space size="small">
        <n-tag type="success">{{ t('integrate.willAdd', { n: mergeDone.added }) }}</n-tag>
        <n-tag type="warning">{{ t('integrate.willSkip', { n: mergeDone.skipped }) }}</n-tag>
      </n-space>
      <p v-if="mergeDone.backup_path" class="mono" style="margin: 10px 0 0">
        {{ mergeDone.backup_path }}
      </p>
    </n-card>
  </div>
</template>
