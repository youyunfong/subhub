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
const overwriteExisting = ref(false);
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
  { title: t("integrate.previewCols.0"), key: "name", ellipsis: { tooltip: true } },
  { title: t("integrate.previewCols.1"), key: "type", width: 90 },
  { title: t("integrate.previewCols.2"), key: "server", ellipsis: { tooltip: true } },
  { title: t("integrate.previewCols.3"), key: "port", width: 80 },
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
        { size: "small", bordered: false, type: verdictTagType[row.verdict] || "default" },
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
    probeFailedMsg.value = "";
    if (parseResult.value.node_count === 0) {
      message.warning(parseResult.value.note || t("integrate.emptyInput"));
      return;
    }
    message.success(
      `${t("integrate.resultTitle")}: ${parseResult.value.kind} × ${parseResult.value.node_count}`
    );
  } catch (e) {
    message.error(`${t("common.error")}: ${e.message}`);
    return;
  } finally {
    parsing.value = false;
  }
  // 识别成功后自动开始测活，无需再点「测活」
  await doProbe();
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
      overwrite: overwriteExisting.value,
      dryRun: true,
    });
    merging.value = false;
    dialog.warning({
      title: t("integrate.confirmMergeTitle"),
      content: t("integrate.confirmMergeBody", {
        added: prev.added,
        overwritten: prev.overwritten ?? 0,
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
      overwrite: overwriteExisting.value,
    });
    mergeDone.value = applied;
    if (applied.added > 0 || (applied.overwritten ?? 0) > 0) {
      message.success(
        t("integrate.mergeDone", {
          added: applied.added,
          overwritten: applied.overwritten ?? 0,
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
  <div class="page integrate-page">
    <p class="page-subtitle">{{ t('integrate.subtitle') }}</p>

    <div class="workspace">
      <!-- 左：输入 -->
      <n-card size="small" class="input-card">
        <template #header>
          <span class="card-title">{{ t('integrate.inputTitle') }}</span>
        </template>
        <n-input
          v-model:value="text"
          type="textarea"
          :rows="10"
          :placeholder="t('integrate.placeholder')"
        />
        <div class="input-actions">
          <n-button
            type="primary"
            :loading="parsing || probing"
            :disabled="parsing || probing"
            @click="doParse"
          >
            {{
              parsing
                ? t('integrate.recognizing')
                : probing
                  ? t('integrate.probing')
                  : t('integrate.recognize')
            }}
          </n-button>
          <n-button v-if="phase !== 'input'" quaternary @click="resetAll">
            {{ t('integrate.reset') }}
          </n-button>
        </div>
      </n-card>

      <!-- 右：识别与测活 -->
      <n-card size="small" class="work-card">
        <template #header>
          <span class="card-title">{{ t('integrate.workTitle') }}</span>
        </template>

        <div v-if="!parseResult" class="guide">
          <div class="guide-title">{{ t('integrate.guideTitle') }}</div>
          <ol class="guide-steps">
            <li>{{ t('integrate.guide1') }}</li>
            <li>{{ t('integrate.guide2') }}</li>
            <li>{{ t('integrate.guide3') }}</li>
          </ol>
        </div>

        <template v-else>
          <div class="result-tags">
            <n-tag :type="kindTagType[parseResult.kind] || 'default'" :bordered="false">
              {{ parseResult.kind }}
            </n-tag>
            <n-tag :bordered="false">
              {{ t('integrate.nodeCount') }}: {{ parseResult.node_count }}
            </n-tag>
            <n-tag
              v-if="parseResult.downloaded_from"
              type="info"
              :bordered="false"
              class="download-tag"
            >
              {{ t('integrate.downloadedFrom') }}: {{ parseResult.downloaded_from }}
            </n-tag>
          </div>

          <n-alert v-if="parseResult.note" type="info" :show-icon="false" class="note-alert">
            {{ t('integrate.note') }}: {{ parseResult.note }}
          </n-alert>

          <!-- 识别结果 / 测活中 -->
          <template v-if="phase === 'recognized' || phase === 'probing'">
            <n-data-table
              v-if="parseResult.nodes_preview.length"
              :columns="previewColumns"
              :data="parseResult.nodes_preview"
              :row-key="(_, i) => i"
              size="small"
              :max-height="240"
            />
            <div v-if="phase === 'probing'" class="progress-block">
              <div class="progress-title">{{ t('integrate.progress') }}</div>
              <n-progress type="line" :percentage="progressPercent" processing />
              <p class="progress-text">
                {{ t('integrate.progressOf', { done: progress.done, total: progress.total }) }}
                <span v-if="progress.last_name" class="mono current-name">
                  · {{ t('integrate.current', { name: progress.last_name }) }}
                </span>
              </p>
            </div>
            <div v-if="phase === 'recognized'" class="action-row">
              <n-button
                type="primary"
                :disabled="parseResult.node_count === 0"
                @click="doProbe"
              >
                {{ t('integrate.probe') }}
              </n-button>
            </div>
          </template>

          <!-- 测活结果 -->
          <template v-if="phase === 'probed'">
            <n-alert v-if="!selfCheckPassed" type="warning" class="self-check-alert">
              {{ t('integrate.selfCheckWarn') }}
            </n-alert>
            <n-data-table
              v-if="results.length"
              :columns="resultColumns"
              :data="results"
              :row-key="(row) => row.name"
              size="small"
              :max-height="260"
            />
            <div class="action-row">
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
              <n-checkbox v-model:checked="overwriteExisting">
                {{ t('integrate.mergeOverwrite') }}
              </n-checkbox>
              <n-button quaternary :disabled="probing" @click="doProbe">
                {{ t('integrate.reProbe') }}
              </n-button>
            </div>
          </template>

          <n-alert v-if="probeFailedMsg" type="error" class="probe-failed">
            {{ probeFailedMsg }}
          </n-alert>

          <!-- 入库结果 -->
          <div v-if="mergeDone" class="merge-done">
            <div class="merge-done-title">{{ t('integrate.mergeDoneTitle') }}</div>
            <div class="merge-done-tags">
              <n-tag type="success" :bordered="false">
                {{ t('integrate.willAdd', { n: mergeDone.added }) }}
              </n-tag>
              <n-tag v-if="mergeDone.overwritten" type="info" :bordered="false">
                {{ t('integrate.willOverwrite', { n: mergeDone.overwritten }) }}
              </n-tag>
              <n-tag type="warning" :bordered="false">
                {{ t('integrate.willSkip', { n: mergeDone.skipped }) }}
              </n-tag>
            </div>
            <p v-if="mergeDone.backup_path" class="mono backup-path">
              {{ mergeDone.backup_path }}
            </p>
          </div>
        </template>
      </n-card>
    </div>
  </div>
</template>

<style scoped>
.page.integrate-page {
  max-width: 1180px;
}
.workspace {
  display: grid;
  grid-template-columns: minmax(320px, 0.85fr) minmax(0, 1.35fr);
  gap: 16px;
  align-items: start;
}
.card-title {
  font-size: 15px;
  font-weight: 600;
  color: #1f2329;
}
.input-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 12px;
}
.work-card {
  min-height: 300px;
}
.guide {
  padding: 6px 0 4px;
  color: #667085;
}
.guide-title {
  font-size: 13px;
  font-weight: 600;
  color: #344054;
  margin-bottom: 12px;
}
.guide-steps {
  margin: 0;
  padding: 0;
  list-style: none;
  counter-reset: step;
  display: grid;
  gap: 12px;
}
.guide-steps li {
  counter-increment: step;
  display: flex;
  gap: 10px;
  align-items: flex-start;
  font-size: 13px;
  line-height: 1.6;
}
.guide-steps li::before {
  content: counter(step);
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: rgba(24, 160, 88, 0.12);
  color: #18a058;
  font-size: 12px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-top: 1px;
}
.result-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.download-tag {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.note-alert {
  margin-bottom: 12px;
}
.progress-block {
  margin-top: 14px;
}
.progress-title {
  font-size: 13px;
  font-weight: 600;
  color: #344054;
  margin-bottom: 8px;
}
.progress-text {
  margin: 8px 0 0;
  font-size: 13px;
  color: #667085;
}
.current-name {
  margin-left: 4px;
  color: #98a2b3;
}
.action-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 14px;
}
.self-check-alert {
  margin-bottom: 12px;
}
.probe-failed {
  margin-top: 12px;
}
.merge-done {
  margin-top: 14px;
  padding-top: 14px;
  border-top: 1px solid #eef0f3;
}
.merge-done-title {
  font-size: 13px;
  font-weight: 600;
  color: #344054;
  margin-bottom: 8px;
}
.merge-done-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.backup-path {
  margin: 10px 0 0;
  color: #667085;
  font-size: 12px;
  word-break: break-all;
}
@media (max-width: 880px) {
  .workspace {
    grid-template-columns: 1fr;
  }
}
</style>
