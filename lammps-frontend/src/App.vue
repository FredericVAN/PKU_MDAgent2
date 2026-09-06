<template>
  <div class="app-shell">
    <header class="app-header">
      <div class="header-inner">
        <div class="brand">
          <span class="brand-badge"><el-icon><Cpu /></el-icon></span>
          <div class="brand-text">
            <span class="brand-kicker">{{ t('app.kicker') }}</span>
            <h1>{{ t('app.title') }}</h1>
            <p>{{ t('app.subtitle') }}</p>
          </div>
        </div>

        <div class="header-tools">
          <button type="button" class="connection-pill" :class="{ online: backendConnected }" :title="t('header.retryConnection')" @click="refreshBackendStatus">
            <i />{{ backendConnected ? t('header.online') : t('header.offline') }}
          </button>
          <button class="icon-btn" :title="t('header.newChat')" @click="newChat">
            <el-icon><EditPen /></el-icon><span>{{ t('header.newChat') }}</span>
          </button>
          <button class="icon-btn" :title="t('header.history')" @click="openHistory">
            <el-icon><Clock /></el-icon><span>{{ t('header.history') }}</span>
          </button>
          <div class="lang-toggle engine-toggle" :title="t('engine.label')">
            <button :class="{ active: engine === 'workflow' }" :disabled="loading" @click="setEngine('workflow')">{{ t('engine.workflow') }}</button>
            <button v-if="harnessAvailable" :class="{ active: engine === 'harness' }" :disabled="loading" @click="setEngine('harness')">{{ t('engine.harness') }}</button>
          </div>
          <div class="lang-toggle">
            <button :class="{ active: locale === 'en' }" @click="changeLocale('en')">EN</button>
            <button :class="{ active: locale === 'zh' }" @click="changeLocale('zh')">中文</button>
          </div>
        </div>
      </div>

      <div v-if="messages.length > 0 && currentEngine !== 'harness'" class="stepper-bar">
        <div class="stepper">
          <template v-for="(step, i) in STEP_ORDER" :key="step">
            <div class="step" :class="stepStatus(i)">
              <span class="step-dot">
                <el-icon v-if="stepStatus(i) === 'done'"><Check /></el-icon>
                <el-icon v-else-if="stepStatus(i) === 'error'"><Close /></el-icon>
                <el-icon v-else-if="stepStatus(i) === 'active'" class="spin-icon"><Loading /></el-icon>
                <span v-else class="step-num">{{ i + 1 }}</span>
              </span>
              <span class="step-label">{{ nodeLabel(step) }}</span>
            </div>
            <div v-if="i < STEP_ORDER.length - 1" class="step-connector" :class="{ filled: stepStatus(i) === 'done' }" />
          </template>
        </div>
      </div>
    </header>

    <main class="app-main">
      <div class="chat-panel" ref="scrollContainer">
        <div v-if="viewingHistoryId" class="history-banner">
          <el-icon><Clock /></el-icon>
          <span>{{ t('history.viewing') }}</span>
          <el-button text type="primary" size="small" @click="newChat">{{ t('history.backToLive') }}</el-button>
        </div>

        <section v-if="messages.length > 0" class="task-overview">
          <div class="task-overview-copy">
            <span class="overview-eyebrow">{{ t('workspace.currentRun') }}</span>
            <h2>{{ currentTask }}</h2>
            <div class="overview-meta">
              <span>{{ currentEngine === 'harness' ? t('engine.harness') : t('engine.workflow') }}</span>
              <i />
              <span>{{ activeStage }}</span>
            </div>
          </div>
          <div class="task-overview-status">
            <span class="run-status" :class="runStatusClass"><i />{{ runStatusLabel }}</span>
            <div v-if="currentEngine !== 'harness'" class="overview-progress" :aria-label="t('workspace.progress')">
              <span :style="{ width: `${workflowProgress}%` }" />
            </div>
            <small v-if="currentEngine !== 'harness'">{{ workflowProgress }}% {{ t('workspace.progress') }}</small>
          </div>
        </section>

        <div v-if="filteredMessages.length === 0 && !loading" class="empty-state">
          <div class="empty-visual">
            <span class="empty-orbit empty-orbit-one" />
            <span class="empty-orbit empty-orbit-two" />
            <span class="empty-core"><el-icon><Cpu /></el-icon></span>
          </div>
          <span class="empty-badge">{{ t('empty.badge') }}</span>
          <p class="empty-title">{{ t('empty.title') }}</p>
          <p class="empty-desc">{{ t('empty.desc') }}</p>
          <div class="value-strip">
            <span><b>01</b>{{ t('empty.generate') }}</span>
            <i />
            <span><b>02</b>{{ t('empty.validate') }}</span>
            <i />
            <span><b>03</b>{{ t('empty.execute') }}</span>
            <i />
            <span><b>04</b>{{ t('empty.evaluate') }}</span>
          </div>
          <div class="example-block">
            <span class="example-label">{{ t('empty.tryLabel') }}</span>
            <div class="example-chips">
              <div v-for="(ex, i) in exampleList" :key="i" class="example-chip" @click="input = ex">
                <span class="example-index">0{{ i + 1 }}</span>
                <small>{{ exampleLabels[i] }}</small>
                <span>{{ ex }}</span>
                <el-icon><Right /></el-icon>
              </div>
            </div>
          </div>
        </div>

        <div class="message-list">
          <div
            v-for="(msg, idx) in filteredMessages"
            :key="idx"
            class="message-item"
            :style="{ '--accent': getColor(msg.node) }"
          >
            <div class="message-rail">
              <span class="marker-dot">
                <el-icon v-if="getIcon(msg.node)"><component :is="getIcon(msg.node)" /></el-icon>
              </span>
              <span class="rail-line" />
            </div>

            <div class="message-body">
              <div class="message-head">
                <span class="message-title">{{ nodeLabel(msg.node) }}</span>
                <span
                  v-if="['generate', 'check_potentials', 'check_syntax', 'repair'].includes(msg.node) && attemptNumber(msg, idx)"
                  class="attempt-badge"
                >{{ t('workflow.attempt', { current: attemptNumber(msg, idx), max: MAX_GENERATE_ATTEMPTS }) }}</span>
                <span class="message-time">{{ msg.timestamp }}</span>
              </div>

              <!-- INIT 阶段：展示用户输入 -->
              <template v-if="msg.node === 'init' && msg.state.user_input">
                <div class="panel user-panel">
                  <span class="user-panel-mark">›</span>
                  <p class="user-input-text">{{ msg.state.user_input }}</p>
                </div>
              </template>

              <!-- GENERATE 阶段：展示代码和文件名列表 -->
              <template v-else-if="msg.node === 'generate' && (msg.state.lammps_code || msg.state.checkout_filename_list)">
                <div v-if="msg.state.lammps_code" class="panel code-panel">
                  <div class="code-toolbar">
                    <span class="code-lang">LAMMPS Script</span>
                    <el-button text size="small" class="copy-btn" @click="copyCode(msg.state.lammps_code)">
                      <el-icon><CopyDocument /></el-icon>&nbsp;{{ t('generate.copy') }}
                    </el-button>
                  </div>
                  <pre class="code-block">{{ msg.state.lammps_code }}</pre>
                </div>
                <div v-if="msg.state.checkout_filename_list && msg.state.checkout_filename_list.length" class="panel">
                  <div class="panel-subtitle"><el-icon><Document /></el-icon>&nbsp;{{ t('generate.filesToGenerate') }}</div>
                  <div class="chip-grid">
                    <div
                      v-for="(file, i) in msg.state.checkout_filename_list"
                      :key="`${file}-${i}`"
                      class="file-chip"
                    >
                      <el-icon class="file-chip-icon"><Document /></el-icon>
                      <span class="file-chip-name">{{ getFileName(file) }}</span>
                    </div>
                  </div>
                </div>
              </template>

              <!-- 势函数与语法检查：完整展示每轮检查状态和反馈 -->
              <template v-else-if="['check_potentials', 'check_syntax'].includes(msg.node)">
                <div class="panel check-panel" :class="isCheckPassed(msg) ? 'check-panel-pass' : 'check-panel-fail'">
                  <div class="check-summary">
                    <el-icon><component :is="isCheckPassed(msg) ? Check : Close" /></el-icon>
                    <strong>{{ isCheckPassed(msg) ? t('workflow.passed') : t('workflow.failed') }}</strong>
                    <el-tag v-if="msg.node === 'check_syntax' && msg.state.syntax_probe_status" size="small" effect="plain">
                      {{ t('syntax.probeStatus') }}: {{ msg.state.syntax_probe_status }}
                    </el-tag>
                  </div>
                  <pre v-if="msg.node !== 'check_syntax' || isCheckPassed(msg) || !syntaxDiagnostics(msg).length" class="check-detail">{{ checkDetail(msg) }}</pre>

                  <div v-if="msg.node === 'check_syntax' && syntaxDiagnostics(msg).length" class="diagnostic-list">
                    <div v-for="(diagnostic, diagnosticIndex) in syntaxDiagnostics(msg)" :key="diagnosticKey(diagnostic, diagnosticIndex)" class="diagnostic-card">
                      <div class="diagnostic-head">
                        <el-tag :type="diagnosticIndex === 0 ? 'danger' : 'warning'" size="small" effect="plain">
                          {{ diagnosticIndex === 0 ? t('syntax.authoritative') : t('syntax.advisory') }}
                        </el-tag>
                        <code v-if="diagnosticCommand(diagnostic)">{{ diagnosticCommand(diagnostic) }}</code>
                        <span v-if="diagnostic.category" class="diagnostic-category">{{ diagnostic.category }}</span>
                      </div>
                      <div class="diagnostic-message">{{ diagnostic.message || t('syntax.unknownError') }}</div>
                      <pre v-if="diagnostic.offending_line" class="diagnostic-line">{{ diagnostic.offending_line }}</pre>
                    </div>
                  </div>

                  <details v-if="msg.node === 'check_syntax' && syntaxDiagnostics(msg).length && successfulSyntaxDocs(msg).length" class="syntax-docs">
                    <summary>{{ t('syntax.officialDocs', { count: successfulSyntaxDocs(msg).length }) }}</summary>
                    <div v-for="(doc, docIndex) in successfulSyntaxDocs(msg)" :key="doc.doc_id || docIndex" class="syntax-doc-item">
                      <strong>{{ doc.title || doc.source || doc.doc_id }}</strong>
                      <span v-if="doc.documentation_version">{{ doc.documentation_version }}</span>
                      <pre v-if="doc.content">{{ doc.content }}</pre>
                    </div>
                  </details>
                </div>
              </template>

              <!-- REPAIR 阶段：展示受约束补丁是否成功及修复后的脚本 -->
              <template v-else-if="msg.node === 'repair'">
                <div class="panel repair-panel" :class="repairWasApplied(msg) ? 'repair-panel-pass' : 'repair-panel-fail'">
                  <div class="check-summary">
                    <el-icon><component :is="repairWasApplied(msg) ? Check : WarningFilled" /></el-icon>
                    <strong>{{ repairWasApplied(msg) ? t('repair.applied') : t('repair.rejected') }}</strong>
                    <el-tag v-if="msg.state.repair_strategy" size="small" effect="plain">{{ msg.state.repair_strategy }}</el-tag>
                  </div>
                  <p v-if="msg.message" class="repair-message">{{ msg.message }}</p>
                  <pre v-if="msg.state.repair_error" class="check-detail">{{ msg.state.repair_error }}</pre>
                </div>
                <div v-if="repairWasApplied(msg) && msg.state.lammps_code" class="panel code-panel">
                  <div class="code-toolbar">
                    <span class="code-lang">{{ t('repair.updatedScript') }}</span>
                    <el-button text size="small" class="copy-btn" @click="copyCode(msg.state.lammps_code)">
                      <el-icon><CopyDocument /></el-icon>&nbsp;{{ t('generate.copy') }}
                    </el-button>
                  </div>
                  <pre class="code-block">{{ msg.state.lammps_code }}</pre>
                </div>
              </template>

              <!-- RUN 阶段：展示运行结果和按钮 -->
              <template v-else-if="msg.node === 'run' && msg.state.run_result">
                <div class="panel">
                  <div class="panel-toolbar">
                    <div class="panel-subtitle-row">
                      <span class="panel-subtitle-plain">{{ nodeLabel('run') }}</span>
                      <el-tag v-if="msg.state.generate_dir" size="small" class="dir-tag" @click="copyDir(msg.state.abs_generate_dir || msg.state.generate_dir)">
                        <el-icon><FolderOpened /></el-icon>&nbsp;{{ msg.state.generate_dir }}
                      </el-tag>
                    </div>
                    <el-button
                      v-if="msg.state.generate_dir"
                      type="primary"
                      size="small"
                      plain
                      @click="runShowModel()"
                    >{{ !runResultShowModel ? t('run.raw') : t('run.processed') }}</el-button>
                  </div>

                  <pre v-if="runResultShowModel" class="code-block">{{ msg.state.run_result.extra_info }}</pre>
                  <div v-else class="stat-grid">
                    <div
                      v-for="[key, item] in filteredStats(msg.state.run_result.extra_info['log.lammps'])"
                      :key="key"
                      class="stat-item"
                    >
                      <div class="stat-label">{{ statLabel(key) }}</div>
                      <div
                        class="stat-value"
                        :class="{ 'stat-good': item === true, 'stat-bad': item === false }"
                      >{{ formatStatValue(item) }}</div>
                    </div>
                  </div>
                  <div class="summary-rows">
                    <div class="summary-row">
                      <span class="summary-label perf">{{ t('stats.performance_info') }}</span>
                      <span class="summary-value">{{ msg.state.run_result.extra_info['log.lammps']['performance_info'] }}</span>
                    </div>
                    <div class="summary-row">
                      <span class="summary-label warn">{{ t('stats.warnings') }}</span>
                      <span class="summary-value">{{ msg.state.run_result.extra_info['log.lammps']['warnings'] }}</span>
                    </div>
                    <div class="summary-row">
                      <span class="summary-label ok">{{ t('stats.summary') }}</span>
                      <span class="summary-value">{{ msg.state.run_result.extra_info['log.lammps']['summary'] }}</span>
                    </div>
                  </div>
                </div>

                <div v-if="messageFiles(msg).length" class="panel">
                  <template v-if="messageFiles(msg).some(isImage)">
                    <div class="panel-subtitle"><el-icon><Picture /></el-icon>&nbsp;{{ t('run.images') }}</div>
                    <div class="image-grid">
                      <div v-for="(file, i) in messageFiles(msg)" :key="i">
                        <div v-if="isImage(file)" class="image-card">
                          <img
                            :src="`${apiBase}/file?path=${encodeURIComponent(file)}`"
                            :alt="getFileName(file)"
                            @click="previewImage(file)"
                          >
                          <div class="image-card-footer">
                            <span class="image-card-name">{{ getFileName(file) }}</span>
                            <el-button type="primary" link size="small" @click="downloadFile(file)">{{ t('run.download') }}</el-button>
                          </div>
                        </div>
                      </div>
                    </div>
                  </template>

                  <template v-if="messageFiles(msg).some(f => !isImage(f) && !getFileName(f).includes('in.'))">
                    <div class="panel-subtitle" style="margin-top: 20px;"><el-icon><Document /></el-icon>&nbsp;{{ t('run.files') }}</div>
                    <div class="chip-grid">
                      <div v-for="(file, i) in messageFiles(msg)" :key="i">
                        <div
                          v-if="!isImage(file) && !getFileName(file).includes('in.')"
                          class="file-chip file-chip-clickable"
                          @click="previewFile(file)"
                        >
                          <el-icon class="file-chip-icon"><Document /></el-icon>
                          <span class="file-chip-name">{{ getFileName(file) }}</span>
                          <el-button type="primary" link size="small" @click.stop="downloadFile(file)">{{ t('run.download') }}</el-button>
                        </div>
                      </div>
                    </div>
                  </template>
                </div>
              </template>

              <!-- ERROR 阶段：展示后端报错 -->
              <template v-else-if="msg.node === 'error'">
                <div class="panel error-panel">
                  <pre class="code-block error-block">{{ msg.message }}</pre>
                </div>
              </template>

              <!-- EVAL 阶段：展示评估结果 -->
              <template v-else-if="msg.node === 'eval' && msg.state.eval_result">
                <div class="panel">
                  <div class="panel-toolbar">
                    <span class="panel-subtitle-plain">{{ nodeLabel('eval') }}</span>
                    <el-button
                      v-if="msg.state.generate_dir"
                      type="primary"
                      size="small"
                      plain
                      @click="evalShowModel()"
                    >{{ !evalResultShowModel ? t('run.raw') : t('run.processed') }}</el-button>
                  </div>
                  <pre v-if="evalResultShowModel" class="code-block">{{ msg.state.eval_result }}</pre>
                  <div v-else class="stat-grid">
                    <div
                      v-for="item in stringToJson(msg.state.eval_result).module_detail"
                      :key="item.id"
                      class="stat-item"
                    >
                      <div class="stat-label">{{ item.name }}</div>
                      <div class="stat-value">{{ item.score }}</div>
                    </div>
                    <div
                      v-for="item in stringToJson(msg.state.eval_result).penalty_detail"
                      :key="item.id"
                      class="stat-item stat-item-penalty"
                    >
                      <div class="stat-label">{{ item.name }}</div>
                      <div class="stat-value">{{ item.score }}</div>
                    </div>
                  </div>
                  <div v-if="msg.state.final_score" class="final-score">
                    <span>{{ t('eval.finalScore') }}</span>
                    <strong>{{ msg.state.final_score }}</strong>
                  </div>
                </div>
              </template>

              <!-- WORKFLOW END：明确展示完成或终止原因 -->
              <template v-else-if="msg.node === 'workflow_end'">
                <div class="panel workflow-end-panel" :class="msg.status === 'success' ? 'workflow-end-success' : 'workflow-end-fail'">
                  <div class="check-summary">
                    <el-icon><component :is="msg.status === 'success' ? Check : WarningFilled" /></el-icon>
                    <strong>{{ workflowEndMessage(msg) }}</strong>
                  </div>
                  <pre v-if="workflowEndDetail(msg)" class="check-detail">{{ workflowEndDetail(msg) }}</pre>
                </div>
              </template>

              <!-- HARNESS：模型推理文本 -->
              <template v-else-if="msg.node === 'assistant'">
                <div class="panel assistant-panel">
                  <p class="assistant-text">{{ msg.message }}</p>
                </div>
              </template>

              <!-- HARNESS：工具调用 + 结果 + 本次涉及的输入/输出文件 -->
              <template v-else-if="msg.node === 'tool_call'">
                <div class="panel tool-panel">
                  <div class="panel-toolbar">
                    <el-tag size="small" type="info" effect="plain" class="tool-name-tag">{{ msg.tool }}</el-tag>
                  </div>
                  <pre v-if="msg.args" class="code-block tool-args">{{ formatToolArgs(msg.args) }}</pre>
                  <div class="panel-subtitle">{{ t('harness.toolResult') }}</div>
                  <pre class="code-block">{{ msg.result }}</pre>

                  <template v-if="msg.state && msg.state.input_files && msg.state.input_files.length">
                    <div class="panel-subtitle" style="margin-top: 14px;"><el-icon><Document /></el-icon>&nbsp;{{ t('harness.inputFiles') }}</div>
                    <div class="chip-grid">
                      <div v-for="f in msg.state.input_files" :key="f" class="file-chip file-chip-clickable" @click="previewFile(harnessFilePath(msg, f))">
                        <el-icon class="file-chip-icon"><Document /></el-icon>
                        <span class="file-chip-name">{{ f }}</span>
                        <el-button type="primary" link size="small" @click.stop="downloadFile(harnessFilePath(msg, f))">{{ t('run.download') }}</el-button>
                      </div>
                    </div>
                  </template>

                  <template v-if="msg.state && msg.state.output_files && msg.state.output_files.length">
                    <div class="panel-subtitle" style="margin-top: 14px;"><el-icon><Document /></el-icon>&nbsp;{{ t('harness.outputFiles') }}</div>
                    <div class="chip-grid">
                      <div v-for="f in msg.state.output_files" :key="f" class="file-chip file-chip-clickable" @click="previewFile(harnessFilePath(msg, f))">
                        <el-icon class="file-chip-icon"><Document /></el-icon>
                        <span class="file-chip-name">{{ f }}</span>
                        <el-button type="primary" link size="small" @click.stop="downloadFile(harnessFilePath(msg, f))">{{ t('run.download') }}</el-button>
                      </div>
                    </div>
                  </template>

                  <div v-if="msg.state && msg.state.final_score" class="final-score">
                    <span>{{ t('eval.finalScore') }}</span>
                    <strong>{{ msg.state.final_score }}</strong>
                  </div>
                </div>
              </template>

              <!-- HARNESS：上下文压缩提示 -->
              <template v-else-if="msg.node === 'context_compacted'">
                <div class="panel compacted-panel">{{ msg.message }}</div>
              </template>

              <!-- HARNESS：结束 -->
              <template v-else-if="msg.node === 'done'">
                <div class="panel done-panel">{{ msg.message }}</div>
              </template>
            </div>
          </div>

          <div v-if="loading" class="message-item thinking-item">
            <div class="message-rail">
              <span class="marker-dot marker-dot-loading"><el-icon class="spin-icon"><Loading /></el-icon></span>
            </div>
            <div class="message-body">
              <div class="thinking-text">
                <span class="thinking-dots"><i /><i /><i /></span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </main>

    <!-- 图片预览弹窗 -->
    <el-dialog v-model="imgDialogVisible" width="auto" :show-close="true" center class="preview-dialog">
      <img :src="imgPreviewUrl" class="preview-dialog-img" />
    </el-dialog>

    <!-- 文本文件预览弹窗 -->
    <el-dialog v-model="filePreviewVisible" :title="`${t('run.preview')} · ${filePreviewName}`" width="min(900px, 92vw)" class="file-preview-dialog">
      <div v-loading="filePreviewLoading" :element-loading-text="t('run.previewLoading')" class="file-preview-body">
        <el-alert
          v-if="filePreviewTruncated"
          :title="t('run.previewTruncated')"
          type="warning"
          :closable="false"
          show-icon
          class="file-preview-alert"
        />
        <pre class="file-preview-content">{{ filePreviewContent }}</pre>
      </div>
    </el-dialog>

    <!-- 历史记录抽屉 -->
    <el-drawer v-model="historyDrawerVisible" :title="t('history.title')" direction="rtl" size="380px" @open="fetchHistoryList">
      <div v-if="historyLoading" class="history-loading"><el-icon class="spin-icon"><Loading /></el-icon></div>
      <div v-else-if="historyError" class="history-error">
        <el-alert :title="historyError" type="error" :closable="false" show-icon />
        <el-button type="primary" plain @click="fetchHistoryList">{{ t('history.retry') }}</el-button>
      </div>
      <div v-else-if="historyList.length === 0" class="history-empty">{{ t('history.empty') }}</div>
      <div v-else class="history-list">
        <div
          v-for="item in historyList"
          :key="item.id"
          class="history-item"
          :class="{ active: item.id === viewingHistoryId }"
          @click="loadHistoryItem(item.id)"
        >
          <div class="history-item-top">
            <div class="history-item-tags">
              <el-tag :type="item.status === 'error' ? 'danger' : 'success'" size="small" effect="plain">
                {{ item.status === 'error' ? t('history.statusError') : t('history.statusSuccess') }}
              </el-tag>
              <el-tag size="small" effect="plain" type="info">
                {{ item.engine === 'harness' ? t('engine.harness') : t('engine.workflow') }}
              </el-tag>
            </div>
            <span class="history-item-time">{{ formatTime(item.created_at) }}</span>
          </div>
          <div class="history-item-text">{{ item.user_input }}</div>
          <div class="history-item-bottom">
            <span v-if="item.final_score" class="history-item-score">{{ t('history.score') }}: {{ item.final_score }}</span>
            <el-button text type="danger" size="small" @click.stop="deleteHistoryItem(item.id)">{{ t('history.delete') }}</el-button>
          </div>
        </div>
      </div>
    </el-drawer>

    <footer class="input-bar">
      <div class="input-inner-wrap">
        <div class="input-inner">
          <el-input
            v-model="input"
            class="task-input"
            :disabled="loading"
            :rows="2"
            type="textarea"
            :placeholder="t('input.placeholder')"
            @keydown.enter.exact.prevent="send"
            resize="none"
          />
          <el-button
            type="primary"
            class="send-btn"
            size="large"
            @click="send"
            :loading="loading"
            :aria-label="t('input.send')"
          >
            <el-icon v-if="!loading"><Promotion /></el-icon>
          </el-button>
        </div>
        <div class="input-meta">
          <span class="input-privacy"><i />{{ t('input.local') }}</span>
          <span>{{ t('input.hint') }}</span>
        </div>
      </div>
    </footer>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick, onMounted, onBeforeUnmount } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { setLocale } from './i18n'
import {
  Edit, Cpu, Star, User, Picture, Document, WarningFilled,
  Promotion, Loading, CopyDocument, FolderOpened, Clock, EditPen,
  Check, Close, ChatDotRound, Tools, Connection, Right,
} from '@element-plus/icons-vue'

const { t, tm, te, locale } = useI18n()

function changeLocale(l) {
  setLocale(l)
}

// 后端地址：优先使用显式配置；本地开发时自动识别 8000/8001，避免重启后端口变化导致历史记录“消失”。
const configuredApiBase = (import.meta.env.VITE_API_BASE || '').replace(/\/$/, '')
const apiBase = ref(configuredApiBase || 'http://localhost:8000')
const backendConnected = ref(false)

function apiUrl(path) {
  return `${apiBase.value}${path}`
}

function apiCandidates() {
  const candidates = [
    configuredApiBase,
    window.location.origin,
    'http://127.0.0.1:8000',
    'http://localhost:8000',
    'http://127.0.0.1:8001',
    'http://localhost:8001',
  ].filter(Boolean)
  return [...new Set(candidates.map(item => item.replace(/\/$/, '')))]
}

async function resolveApiBase() {
  for (const candidate of apiCandidates()) {
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 3000)
    try {
      const response = await fetch(`${candidate}/capabilities`, { signal: controller.signal })
      if (!response.ok) continue
      const data = await response.json()
      if (!data.engines || typeof data.engines.workflow !== 'boolean') continue
      apiBase.value = candidate
      backendConnected.value = true
      return data
    } catch {
      // Try the next known local endpoint.
    } finally {
      window.clearTimeout(timeout)
    }
  }
  throw new Error(`Backend unavailable (${apiCandidates().join(', ')})`)
}

let healthCheckTimer = null
let healthCheckPromise = null
let healthCheckFailures = 0

async function refreshBackendStatus() {
  if (healthCheckPromise) return healthCheckPromise
  healthCheckPromise = (async () => {
    try {
      const data = await resolveApiBase()
      healthCheckFailures = 0
      harnessAvailable.value = data.engines?.harness === true
      if (!harnessAvailable.value && engine.value === 'harness') engine.value = 'workflow'
      return true
    } catch {
      healthCheckFailures += 1
      if (healthCheckFailures >= 2) backendConnected.value = false
      return false
    } finally {
      healthCheckPromise = null
    }
  })()
  return healthCheckPromise
}

function refreshWhenVisible() {
  if (!document.hidden) refreshBackendStatus()
}

// 对话区相关
const input = ref('')
const activeTask = ref('')
const messages = ref([])
const loading = ref(false)
const scrollContainer = ref(null)
const viewingHistoryId = ref(null)
let activeAbortController = null
const ACTIVE_SESSION_KEY = 'ai4materials-active-session-v1'

function clearActiveSession() {
  try {
    localStorage.removeItem(ACTIVE_SESSION_KEY)
  } catch {
    // Ignore browsers where persistent storage is unavailable.
  }
}

const exampleList = computed(() => tm('empty.examples'))
const exampleLabels = computed(() => tm('empty.exampleLabels'))

// 底层执行引擎："workflow"（原版 LangGraph StateGraph）或 "harness"（新版 tool-calling harness）
const engine = ref('workflow')
const harnessAvailable = ref(false)
function setEngine(e) {
  if (loading.value) return
  engine.value = e
}

function restoreActiveSession() {
  try {
    const saved = JSON.parse(localStorage.getItem(ACTIVE_SESSION_KEY) || 'null')
    if (!saved || !Array.isArray(saved.messages) || saved.messages.length === 0) return
    messages.value = normalizeHistoryMessages(saved.messages)
    viewingHistoryId.value = saved.viewingHistoryId || null
    activeTask.value = saved.activeTask || ''
    if (saved.engine === 'workflow' || saved.engine === 'harness') engine.value = saved.engine
  } catch {
    clearActiveSession()
  }
}

function persistActiveSession() {
  try {
    if (messages.value.length === 0) {
      clearActiveSession()
      return
    }
    localStorage.setItem(ACTIVE_SESSION_KEY, JSON.stringify({
      messages: messages.value,
      viewingHistoryId: viewingHistoryId.value,
      engine: currentEngine.value,
      activeTask: activeTask.value,
      updatedAt: Date.now(),
    }))
  } catch {
    // Storage may be disabled or full; backend history remains the source of record.
  }
}

onMounted(async () => {
  restoreActiveSession()
  await refreshBackendStatus()
  healthCheckTimer = window.setInterval(refreshBackendStatus, 8000)
  document.addEventListener('visibilitychange', refreshWhenVisible)
})

onBeforeUnmount(() => {
  if (healthCheckTimer) window.clearInterval(healthCheckTimer)
  document.removeEventListener('visibilitychange', refreshWhenVisible)
})
// 当前时间线所属的引擎——以第一条消息的 engine 字段为准（一次运行内不会混用）
const currentEngine = computed(() => (messages.value[0] && messages.value[0].engine) || 'workflow')
watch([messages, viewingHistoryId, activeTask], persistActiveSession, { deep: true })

// 顶部步骤进度条（仅 workflow 引擎适用，harness 的步数不固定）
const STEP_ORDER = ['init', 'generate', 'check_potentials', 'check_syntax', 'repair', 'run', 'eval']
const MAX_GENERATE_ATTEMPTS = 5
const reachedStepIndex = computed(() => {
  let idx = -1
  for (const m of messages.value) {
    const i = STEP_ORDER.indexOf(m.node)
    if (i > idx) idx = i
  }
  return idx
})
const hasErrorNow = computed(() => messages.value.some(
  m => m.node === 'error' || (m.node === 'workflow_end' && m.status === 'error')
))
const currentTask = computed(() => {
  const taskMessage = messages.value.find(message => message.state?.user_input)
  return activeTask.value || taskMessage?.state?.user_input || input.value || t('workspace.untitled')
})
const lastMeaningfulMessage = computed(() => messages.value
  .slice()
  .reverse()
  .find(message => !['workflow_end', 'error'].includes(message.node)))
const activeStage = computed(() => {
  if (!loading.value && messages.value.some(message => message.node === 'workflow_end')) {
    return t('workspace.finished')
  }
  return lastMeaningfulMessage.value
    ? nodeLabel(lastMeaningfulMessage.value.node)
    : t('workspace.preparing')
})
const workflowProgress = computed(() => {
  const terminal = messages.value.find(message => message.node === 'workflow_end')
  if (terminal?.status === 'success') return 100
  if (reachedStepIndex.value < 0) return 0
  return Math.round((reachedStepIndex.value / (STEP_ORDER.length - 1)) * 100)
})
const runStatusClass = computed(() => {
  if (loading.value) return 'running'
  if (hasErrorNow.value) return 'failed'
  if (messages.value.some(message => message.node === 'workflow_end' && message.status === 'success')) return 'completed'
  return 'paused'
})
const runStatusLabel = computed(() => t(`workspace.${runStatusClass.value}`))
function stepStatus(i) {
  if (hasErrorNow.value && i === reachedStepIndex.value + 1) return 'error'
  if (i <= reachedStepIndex.value) return 'done'
  if (i === reachedStepIndex.value + 1 && loading.value) return 'active'
  return 'pending'
}

function scrollToBottom() {
  nextTick(() => {
    const el = scrollContainer.value
    if (el) el.scrollTop = el.scrollHeight
  })
}

function showStreamError(text) {
  messages.value.push({
    node: 'error',
    message: text,
    timestamp: new Date().toLocaleString()
  })
  ElMessage.error(text)
  loading.value = false
}

function newChat() {
  if (activeAbortController) activeAbortController.abort()
  loading.value = false
  messages.value = []
  input.value = ''
  activeTask.value = ''
  viewingHistoryId.value = null
  clearActiveSession()
}

async function send() {
  if (!input.value.trim()) return
  activeTask.value = input.value.trim()
  if (activeAbortController) activeAbortController.abort()
  const controller = new AbortController()
  activeAbortController = controller
  viewingHistoryId.value = null
  messages.value = []
  loading.value = true
  try {
    await resolveApiBase()
  } catch (error) {
    showStreamError(`${t('error.requestFailed')}${error.message || error}`)
    return
  }
  fetch(apiUrl('/run_lammps_agents_stream'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_input: input.value, engine: engine.value }),
    signal: controller.signal,
  }).then(response => {
    if (!response.ok) {
      return response.text().then(text => {
        throw new Error(text || `${t('error.statusCode')}${response.status}`)
      })
    }
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    function read() {
      reader.read().then(({ done, value }) => {
        if (done) {
          if (engine.value === 'workflow') {
            messages.value = normalizeHistoryMessages(messages.value)
          }
          loading.value = false
          return
        }
        buffer += decoder.decode(value, { stream: true })
        let lines = buffer.split('\n\n')
        buffer = lines.pop()
        for (let line of lines) {
          if (line.startsWith('data: ')) {
            const data = JSON.parse(line.slice(6))
            // 增加时间戳
            data.timestamp = new Date().toLocaleString()
            messages.value.push(data)

            // 如果是 run 节点且有 abs_generate_dir，立即刷新文件列表
            if (data.node === 'run' && data.state && data.state.abs_generate_dir) {
              lastGenerateDir.value = data.state.abs_generate_dir
              loadFileList(data.state.abs_generate_dir)
            }
          }
        }
        read()
      }).catch(err => {
        if (err.name === 'AbortError') return
        showStreamError(`${t('error.connectionLost')}${err.message || err}`)
      })
    }
    read()
  }).catch(err => {
    if (err.name === 'AbortError') return
    showStreamError(`${t('error.requestFailed')}${err.message || err}`)
  })
}

// 只展示有内容的节点（workflow / harness 两种引擎的消息形状不同，分开判断）
const filteredMessages = computed(() =>
  messages.value.filter(msg => {
    if (msg.engine === 'harness') {
      return (
        (msg.node === 'assistant' && msg.message) ||
        msg.node === 'tool_call' ||
        (msg.node === 'context_compacted' && msg.message) ||
        msg.node === 'done' ||
        msg.node === 'error'
      )
    }
    return (
      (msg.node === 'init' && msg.state.user_input) ||
      (msg.node === 'generate' && (msg.state.lammps_code || (msg.state.checkout_filename_list && msg.state.checkout_filename_list.length))) ||
      (['check_potentials', 'check_syntax'].includes(msg.node) && msg.message) ||
      msg.node === 'repair' ||
      (msg.node === 'run' && msg.state.run_result) ||
      (msg.node === 'eval' && msg.state.eval_result) ||
      msg.node === 'workflow_end' ||
      msg.node === 'error'
    )
  })
)

watch([filteredMessages, loading], scrollToBottom)

// 节点颜色
function getColor(node) {
  if (node === 'init') return '#667085'
  if (node === 'generate') return '#0f8f7f'
  if (node === 'check_potentials') return '#328176'
  if (node === 'check_syntax') return '#bd7418'
  if (node === 'repair') return '#765b91'
  if (node === 'run') return '#24728a'
  if (node === 'eval') return '#94721f'
  if (node === 'workflow_end') return '#477568'
  if (node === 'error') return '#b84040'
  if (node === 'assistant') return '#765b91'
  if (node === 'tool_call') return '#24728a'
  if (node === 'context_compacted') return '#7c8a86'
  if (node === 'done') return '#0f8f7f'
  return '#667085'
}

// 节点图标
function getIcon(node) {
  if (node === 'init') return User
  if (node === 'generate') return Edit
  if (node === 'check_potentials') return Tools
  if (node === 'check_syntax') return Check
  if (node === 'repair') return Tools
  if (node === 'run') return Cpu
  if (node === 'eval') return Star
  if (node === 'workflow_end') return Check
  if (node === 'error') return WarningFilled
  if (node === 'assistant') return ChatDotRound
  if (node === 'tool_call') return Tools
  if (node === 'context_compacted') return Connection
  if (node === 'done') return Check
  return ''
}

// harness 工具调用返回的 input_files/output_files 只是文件名，拼上沙箱绝对路径才能下载/预览
function harnessFilePath(msg, filename) {
  const dir = (msg.state && (msg.state.abs_generate_dir || msg.state.generate_dir)) || ''
  return `${dir.replace(/[\\/]+$/, '')}/${filename}`
}

// 尝试把 JSON 字符串参数格式化得好看一点，失败就原样展示
function formatToolArgs(args) {
  if (typeof args !== 'string') return args
  try {
    return JSON.stringify(JSON.parse(args), null, 2)
  } catch {
    return args
  }
}

// 节点中文/英文名
function nodeLabel(node) {
  const path = `node.${node}`
  return te(path) ? t(path) : node
}

// 统计字段名/布尔值展示
function statLabel(key) {
  const path = `stats.${key}`
  return te(path) ? t(path) : key
}
function formatStatValue(item) {
  if (item === true) return t('common.yes')
  if (item === false) return t('common.no')
  return item
}
const STAT_SUMMARY_KEYS = ['performance_info', 'warnings', 'summary']
function filteredStats(logLammps) {
  return Object.entries(logLammps || {}).filter(([key]) => !STAT_SUMMARY_KEYS.includes(key))
}

function isCheckPassed(msg) {
  if (msg.node === 'check_potentials') {
    if (typeof msg.state.potential_all_ready === 'boolean') return msg.state.potential_all_ready
    return /(?:✅|就绪|ready|passed)/i.test(checkDetail(msg)) && !/(?:失败|错误|missing|failed|error)/i.test(checkDetail(msg))
  }
  if (msg.node === 'check_syntax') {
    if (typeof msg.state.syntax_check_result === 'boolean') return msg.state.syntax_check_result
    return /(?:通过|passed|no errors)/i.test(checkDetail(msg)) && !/(?:失败|错误|failed|error)/i.test(checkDetail(msg))
  }
  return false
}

function attemptNumber(msg, index) {
  if (msg.state?.generate_time) return msg.state.generate_time
  return filteredMessages.value
    .slice(0, index + 1)
    .filter(item => item.node === 'generate')
    .length
}

function checkDetail(msg) {
  if (msg.node === 'check_potentials') {
    return msg.state.potential_check_message || msg.message || ''
  }
  return msg.state.syntax_errors || msg.message || ''
}

function syntaxDiagnostics(msg) {
  return Array.isArray(msg.state?.syntax_diagnostics) ? msg.state.syntax_diagnostics : []
}

function successfulSyntaxDocs(msg) {
  if (!Array.isArray(msg.state?.syntax_doc_contexts)) return []
  return msg.state.syntax_doc_contexts.filter(doc => doc && doc.status === 'success')
}

function diagnosticCommand(diagnostic) {
  return [diagnostic.command, diagnostic.style].filter(Boolean).join(' ')
}

function diagnosticKey(diagnostic, index) {
  return diagnostic.fingerprint || `${diagnosticCommand(diagnostic)}-${index}`
}

function repairWasApplied(msg) {
  if (typeof msg.state?.repair_applied === 'boolean') return msg.state.repair_applied
  return /^Applied\b/i.test(msg.message || '')
}

function workflowEndMessage(msg) {
  const reason = msg.message || 'incomplete'
  const path = `workflow.${reason}`
  return te(path)
    ? t(path, { attempt: msg.state.generate_time || MAX_GENERATE_ATTEMPTS })
    : reason
}

function workflowEndDetail(msg) {
  if (msg.message === 'syntax_failed') return msg.state.syntax_errors || ''
  if (msg.message === 'repair_failed') return msg.state.repair_error || msg.state.syntax_errors || ''
  if (msg.message === 'potentials_failed') return msg.state.potential_check_message || ''
  if (msg.message === 'workflow_error') return msg.state.workflow_error || ''
  if (msg.message === 'execution_failed') {
    return msg.state.run_result?.summary || msg.state.run_result?.errors?.join('\n') || ''
  }
  if (msg.message === 'evaluation_failed' || msg.message === 'quality_failed') {
    return msg.state.eval_result || ''
  }
  return ''
}

// 文件区相关
const filesByDir = ref({})
const fileLoading = ref(false)
const imgDialogVisible = ref(false)
const imgPreviewUrl = ref('')
const filePreviewVisible = ref(false)
const filePreviewLoading = ref(false)
const filePreviewName = ref('')
const filePreviewContent = ref('')
const filePreviewTruncated = ref(false)


const runResultShowModel = ref(false)
const evalResultShowModel = ref(false)

// 监听 generate_dir 自动加载文件列表
const lastGenerateDir = ref('')
watch(
  () => {
    // 找到最新的 abs_generate_dir
    const last = messages.value.slice().reverse().find(msg => msg.state && msg.state.abs_generate_dir && msg.node === 'run')
    return last ? last.state.abs_generate_dir : ''
  },
  (dir) => {
    if (dir && dir !== lastGenerateDir.value) {
      lastGenerateDir.value = dir
      loadFileList(dir)
    }
  },
  { immediate: true }
)

function loadFileList(dir) {
  fileLoading.value = true
  filesByDir.value = { ...filesByDir.value, [dir]: [] }
  fetch(apiUrl('/list_files_in_dir'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ dir_path: dir })
  })
    .then(res => res.json())
    .then(data => {
      filesByDir.value = { ...filesByDir.value, [dir]: data.files || [] }
      fileLoading.value = false
    })
    .catch(() => {
      fileLoading.value = false
    })
}

function messageFiles(msg) {
  const dir = msg.state.abs_generate_dir || msg.state.generate_dir || ''
  const discovered = filesByDir.value[dir] || []
  if (discovered.length) return discovered

  const outputs = msg.state.run_result?.outputs
  if (!outputs || typeof outputs !== 'object') return []
  return Object.keys(outputs).map(filename => `${dir.replace(/[\\/]+$/, '')}/${filename}`)
}

function getFileName(path) {
  return path.split(/[\\/]/).pop()
}
function isImage(file) {
  return /\.(png|gif|jpe?g|webp)$/i.test(file)
}
function previewImage(file) {
  imgPreviewUrl.value = `${apiBase.value}/file?path=${encodeURIComponent(file)}`
  imgDialogVisible.value = true
}
function previewFile(file) {
  if (isImage(file)) {
    previewImage(file)
    return
  }

  filePreviewVisible.value = true
  filePreviewLoading.value = true
  filePreviewName.value = getFileName(file)
  filePreviewContent.value = ''
  filePreviewTruncated.value = false
  fetch(apiUrl(`/file_preview?path=${encodeURIComponent(file)}`))
    .then(async response => {
      const data = await response.json()
      if (!response.ok) throw new Error(data.error || `${response.status}`)
      return data
    })
    .then(data => {
      filePreviewName.value = data.name || getFileName(file)
      filePreviewContent.value = data.content || ''
      filePreviewTruncated.value = Boolean(data.truncated)
    })
    .catch(error => {
      filePreviewVisible.value = false
      ElMessage.error(`${t('run.previewFailed')}${error.message || error}`)
    })
    .finally(() => {
      filePreviewLoading.value = false
    })
}
function downloadFile(file) {
  window.open(apiUrl(`/file?path=${encodeURIComponent(file)}`))
}

// 复制 generate_dir 路径
function copyDir(dir) {
  navigator.clipboard.writeText(dir)
    .then(() => {
      ElMessage.success(t('common.copySuccess'))
    })
    .catch(() => {
      ElMessage.error(t('common.copyFailPrefix') + dir)
    })
}

// 复制代码
function copyCode(code) {
  navigator.clipboard.writeText(code)
    .then(() => {
      ElMessage.success(t('common.codeCopySuccess'))
    })
    .catch(() => {
      ElMessage.error(t('common.codeCopyFail'))
    })
}

// 运行结果显示模式
function runShowModel() {
  runResultShowModel.value = !runResultShowModel.value;
}

// 评价结果显示模式
function evalShowModel() {
  evalResultShowModel.value = !evalResultShowModel.value;
}

function stringToJson(value) {
  return JSON.parse(value)
}

// 历史记录相关
const historyDrawerVisible = ref(false)
const historyList = ref([])
const historyLoading = ref(false)
const historyError = ref('')

function openHistory() {
  historyDrawerVisible.value = true
}

async function fetchHistoryList() {
  historyLoading.value = true
  historyError.value = ''
  try {
    await resolveApiBase()
    const response = await fetch(apiUrl('/history'))
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const data = await response.json()
    historyList.value = data.items || []
  } catch (error) {
    historyError.value = `${t('history.loadFailed')}: ${error.message || error}`
  } finally {
    historyLoading.value = false
  }
}

async function loadHistoryItem(id) {
  try {
    await resolveApiBase()
    const response = await fetch(apiUrl(`/history/${encodeURIComponent(id)}`))
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const data = await response.json()
    if (activeAbortController) activeAbortController.abort()
    loading.value = false
    messages.value = normalizeHistoryMessages(data.messages || [])
    activeTask.value = data.user_input || ''
    input.value = data.user_input || ''
    viewingHistoryId.value = id
    historyDrawerVisible.value = false
  } catch (error) {
    ElMessage.error(`${t('history.loadFailed')}: ${error.message || error}`)
  }
}

function normalizeHistoryMessages(rawMessages) {
  let attempt = 0
  const normalized = rawMessages.map(message => {
    if (message.node === 'generate') attempt += 1
    if (['generate', 'check_potentials', 'check_syntax', 'repair'].includes(message.node)) {
      return {
        ...message,
        state: { ...(message.state || {}), generate_time: message.state?.generate_time || attempt },
      }
    }
    return message
  })

  if (!normalized.length || normalized.some(message => message.node === 'workflow_end')) {
    return normalized
  }

  const last = normalized[normalized.length - 1]
  if (last.node === 'error') return normalized
  const state = last.state || {}
  let reason = 'incomplete'
  if (state.workflow_error) reason = 'workflow_error'
  else if (last.node === 'repair' && !state.repair_applied) reason = 'repair_failed'
  else if (last.node === 'check_syntax' && state.syntax_check_result !== true) reason = 'syntax_failed'
  else if (last.node === 'check_potentials' && state.potential_all_ready !== true) reason = 'potentials_failed'
  else if (state.run_result?.status && state.run_result.status !== 'success') reason = 'execution_failed'
  else if (last.node === 'eval' && state.eval_result === 'Evaluation failed') reason = 'evaluation_failed'
  else if (last.node === 'eval' && typeof state.reward === 'number' && state.reward < 1) reason = 'quality_failed'
  else if (last.node === 'eval' && (state.reward >= 1 || state.run_result?.status === 'success')) reason = 'completed'
  const status = reason === 'completed' ? 'success' : 'error'
  return [
    ...normalized,
    {
      engine: 'workflow',
      node: 'workflow_end',
      message: reason,
      status,
      timestamp: last.timestamp,
      state: { ...(last.state || {}), generate_time: last.state?.generate_time || attempt },
    },
  ]
}

function deleteHistoryItem(id) {
  ElMessageBox.confirm(t('history.confirmDeleteMsg'), t('history.confirmDeleteTitle'), {
    confirmButtonText: t('history.confirmOk'),
    cancelButtonText: t('history.confirmCancel'),
    type: 'warning',
  }).then(() => {
    fetch(apiUrl(`/history/${encodeURIComponent(id)}`), { method: 'DELETE' })
      .then(res => {
        if (!res.ok) throw new Error()
        ElMessage.success(t('history.deleteSuccess'))
        historyList.value = historyList.value.filter(it => it.id !== id)
        if (viewingHistoryId.value === id) newChat()
      })
      .catch(() => {
        ElMessage.error(t('history.deleteFail'))
      })
  }).catch(() => {})
}

function formatTime(unixSeconds) {
  if (!unixSeconds) return ''
  return new Date(unixSeconds * 1000).toLocaleString()
}
</script>

<style>
:root {
  color-scheme: light;
  --lab-ink: #0b1220;
  --lab-muted: #667085;
  --lab-line: #dfe5e2;
  --lab-paper: #fbfcfa;
  --lab-canvas: #f1f4f1;
  --lab-teal: #0f8f7f;
  --lab-teal-deep: #087166;
  --lab-lime: #c7f36b;
}
* {
  box-sizing: border-box;
}
body {
  margin: 0;
  min-width: 320px;
  min-height: 100vh;
  background: var(--lab-canvas);
  color: var(--lab-ink);
  font-family: Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto,
    'PingFang SC', 'Microsoft YaHei', sans-serif;
  text-rendering: optimizeLegibility;
  -webkit-font-smoothing: antialiased;
}
button, textarea, input {
  font: inherit;
}
::selection {
  background: rgba(15, 143, 127, 0.22);
}
</style>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  padding-bottom: 140px;
}

/* Header */
.app-header {
  position: sticky;
  top: 0;
  z-index: 10;
  background: linear-gradient(135deg, #4f46e5 0%, #4338ca 45%, #3b82f6 100%);
  box-shadow: 0 4px 20px rgba(67, 56, 202, 0.25);
}
.header-inner {
  max-width: 960px;
  margin: 0 auto;
  padding: 16px 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}
.brand {
  display: flex;
  align-items: center;
  gap: 14px;
}
.brand-badge {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 42px;
  height: 42px;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.16);
  color: #fff;
  font-size: 22px;
  flex-shrink: 0;
}
.brand-text h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: #fff;
  letter-spacing: 0.5px;
}
.brand-text p {
  margin: 2px 0 0;
  font-size: 13px;
  color: rgba(255, 255, 255, 0.78);
}

.header-tools {
  display: flex;
  align-items: center;
  gap: 8px;
}
.icon-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  border-radius: 10px;
  border: none;
  background: rgba(255, 255, 255, 0.14);
  color: #fff;
  font-size: 16px;
  cursor: pointer;
  transition: background 0.15s;
}
.icon-btn:hover {
  background: rgba(255, 255, 255, 0.26);
}
.lang-toggle {
  display: flex;
  background: rgba(255, 255, 255, 0.14);
  border-radius: 10px;
  padding: 3px;
  margin-left: 4px;
}
.lang-toggle button {
  border: none;
  background: transparent;
  color: rgba(255, 255, 255, 0.75);
  font-size: 12px;
  font-weight: 600;
  padding: 6px 10px;
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}
.lang-toggle button.active {
  background: #fff;
  color: #4338ca;
}
.engine-toggle button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

/* Step progress bar */
.stepper-bar {
  background: rgba(255, 255, 255, 0.08);
  border-top: 1px solid rgba(255, 255, 255, 0.12);
}
.stepper {
  max-width: 960px;
  margin: 0 auto;
  padding: 12px 24px;
  display: flex;
  align-items: center;
}
.step {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  flex-shrink: 0;
}
.step-dot {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: 700;
  background: rgba(255, 255, 255, 0.14);
  color: rgba(255, 255, 255, 0.65);
  border: 2px solid rgba(255, 255, 255, 0.3);
  flex-shrink: 0;
}
.step-label {
  font-size: 11px;
  color: rgba(255, 255, 255, 0.6);
  white-space: nowrap;
}
.step.done .step-dot {
  background: #10b981;
  border-color: #10b981;
  color: #fff;
}
.step.done .step-label {
  color: rgba(255, 255, 255, 0.9);
}
.step.active .step-dot {
  background: rgba(255, 255, 255, 0.16);
  border-color: #fff;
  color: #fff;
}
.step.active .step-label {
  color: #fff;
  font-weight: 600;
}
.step.error .step-dot {
  background: #ef4444;
  border-color: #ef4444;
  color: #fff;
}
.step.error .step-label {
  color: #fecaca;
}
.step-connector {
  flex: 1;
  height: 2px;
  background: rgba(255, 255, 255, 0.2);
  margin: 0 8px;
  margin-bottom: 18px;
  min-width: 16px;
}
.step-connector.filled {
  background: #10b981;
}

/* Main chat area */
.app-main {
  flex: 1;
  display: flex;
  justify-content: center;
  padding: 28px 20px 0;
}
.chat-panel {
  width: 100%;
  max-width: 960px;
}

.history-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 16px;
  border-radius: 12px;
  background: #eef2ff;
  color: #4338ca;
  font-size: 13px;
  margin-bottom: 20px;
}
.history-banner .el-button {
  margin-left: auto;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 60px 20px;
  color: #94a3b8;
}
.empty-icon {
  font-size: 40px;
  margin-bottom: 14px;
  color: #c7d2fe;
}
.empty-title {
  font-size: 16px;
  font-weight: 600;
  color: #64748b;
  margin: 0 0 6px;
}
.empty-desc {
  font-size: 13px;
  max-width: 400px;
  line-height: 1.6;
  margin: 0;
}
.example-block {
  margin-top: 28px;
  width: 100%;
  max-width: 560px;
}
.example-label {
  font-size: 12px;
  color: #a3aebc;
  display: block;
  margin-bottom: 10px;
}
.example-chips {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.example-chip {
  padding: 10px 14px;
  border-radius: 10px;
  background: #fff;
  border: 1px solid #e5e9f2;
  font-size: 13px;
  color: #475569;
  cursor: pointer;
  text-align: left;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.example-chip:hover {
  border-color: #c7d2fe;
  box-shadow: 0 2px 10px rgba(79, 70, 229, 0.08);
}

.message-list {
  display: flex;
  flex-direction: column;
}

.message-item {
  display: flex;
  gap: 16px;
  padding-bottom: 28px;
}

.message-rail {
  display: flex;
  flex-direction: column;
  align-items: center;
  flex-shrink: 0;
}
.marker-dot {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--accent, #64748b);
  color: #fff;
  font-size: 16px;
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--accent, #64748b) 16%, transparent);
  flex-shrink: 0;
}
.rail-line {
  flex: 1;
  width: 2px;
  margin-top: 4px;
  background: linear-gradient(#e2e8f0, transparent);
}
.message-item:last-child .rail-line {
  display: none;
}

.message-body {
  flex: 1;
  min-width: 0;
  padding-top: 4px;
}
.message-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
}
.message-title {
  font-size: 15px;
  font-weight: 700;
  color: var(--accent, #334155);
}
.message-time {
  font-size: 12px;
  color: #a3aebc;
}

.attempt-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent, #64748b) 10%, #fff);
  color: var(--accent, #64748b);
  font-size: 11px;
  font-weight: 700;
}

.panel {
  background: #fff;
  border: 1px solid #edf0f6;
  border-radius: 14px;
  padding: 16px 18px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  margin-bottom: 10px;
}
.panel:last-child {
  margin-bottom: 0;
}
.panel-subtitle {
  display: flex;
  align-items: center;
  font-size: 13px;
  font-weight: 600;
  color: #475569;
  margin-bottom: 12px;
}
.panel-subtitle-plain {
  font-size: 13px;
  font-weight: 600;
  color: #475569;
}
.panel-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.panel-subtitle-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.user-input-tag {
  height: auto;
  max-width: 100%;
  padding: 8px 14px;
  white-space: normal;
  word-break: break-word;
  line-height: 1.5;
}
.user-input-tag :deep(.el-tag__content) {
  white-space: normal;
}
.dir-tag {
  cursor: pointer;
  max-width: 320px;
}
.dir-tag :deep(.el-tag__content) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* Code block */
.code-panel {
  padding: 0;
  overflow: hidden;
  background: #1e2530;
  border: 1px solid #1e2530;
}
.code-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 14px;
  background: #262f3d;
  border-bottom: 1px solid #323d4d;
}
.code-lang {
  font-size: 12px;
  color: #94a3b8;
  font-family: 'JetBrains Mono', Consolas, monospace;
}
.copy-btn {
  color: #cbd5e1;
}
.code-block {
  margin: 0;
  padding: 16px;
  color: #e2e8f0;
  font-size: 13.5px;
  font-family: 'JetBrains Mono', Consolas, 'Courier New', monospace;
  overflow-x: auto;
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.6;
}

/* Error */
.error-panel {
  background: #fef2f2;
  border-color: #fecaca;
}
.error-block {
  background: transparent;
  color: #b91c1c;
  padding: 0;
}

/* Workflow validation and terminal state */
.check-panel {
  padding: 14px 16px;
}
.check-panel-pass {
  background: #f0fdf4;
  border-color: #bbf7d0;
}
.check-panel-fail {
  background: #fff7ed;
  border-color: #fed7aa;
}
.check-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  color: #334155;
  font-size: 13px;
}
.check-panel-pass .check-summary {
  color: #15803d;
}
.check-panel-fail .check-summary {
  color: #c2410c;
}
.check-detail {
  margin: 10px 0 0;
  padding: 10px 12px;
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.72);
  color: #475569;
  font: 12.5px/1.6 'JetBrains Mono', Consolas, monospace;
  white-space: pre-wrap;
  word-break: break-word;
}
.diagnostic-list {
  display: grid;
  gap: 10px;
  margin-top: 12px;
}
.diagnostic-card {
  padding: 11px 12px;
  border-radius: 10px;
  border: 1px solid #fed7aa;
  background: rgba(255, 255, 255, 0.76);
}
.diagnostic-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 7px;
}
.diagnostic-head code {
  color: #7c2d12;
  font: 600 12px/1.4 'JetBrains Mono', Consolas, monospace;
}
.diagnostic-category {
  color: #9a3412;
  font-size: 11px;
}
.diagnostic-message {
  color: #7c2d12;
  font-size: 13px;
  line-height: 1.55;
}
.diagnostic-line {
  margin: 8px 0 0;
  padding: 8px 10px;
  border-radius: 7px;
  background: #fff7ed;
  color: #9a3412;
  font: 12px/1.5 'JetBrains Mono', Consolas, monospace;
  white-space: pre-wrap;
  word-break: break-word;
}
.syntax-docs {
  margin-top: 12px;
  color: #475569;
  font-size: 12.5px;
}
.syntax-docs summary {
  cursor: pointer;
  color: #4338ca;
  font-weight: 600;
}
.syntax-doc-item {
  display: grid;
  gap: 4px;
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.76);
}
.syntax-doc-item span {
  color: #94a3b8;
  font-size: 11px;
}
.syntax-doc-item pre {
  max-height: 240px;
  margin: 4px 0 0;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font: 12px/1.5 'JetBrains Mono', Consolas, monospace;
}
.repair-panel-pass {
  background: #f5f3ff;
  border-color: #ddd6fe;
}
.repair-panel-pass .check-summary {
  color: #6d28d9;
}
.repair-panel-fail {
  background: #fef2f2;
  border-color: #fecaca;
}
.repair-panel-fail .check-summary {
  color: #b91c1c;
}
.repair-message {
  margin: 10px 0 0;
  color: #475569;
  font-size: 13px;
  line-height: 1.55;
}
.workflow-end-panel {
  border-width: 1px;
}
.workflow-end-success {
  background: #ecfdf5;
  border-color: #a7f3d0;
}
.workflow-end-success .check-summary {
  color: #047857;
}
.workflow-end-fail {
  background: #fef2f2;
  border-color: #fecaca;
}
.workflow-end-fail .check-summary {
  color: #b91c1c;
}

/* Harness: agent reasoning / tool calls / compaction / done */
.assistant-panel {
  background: #f5f3ff;
  border-color: #ddd6fe;
}
.assistant-text {
  margin: 0;
  font-size: 14px;
  color: #4c1d95;
  line-height: 1.6;
  white-space: pre-wrap;
}
.tool-panel .tool-name-tag {
  font-family: 'JetBrains Mono', Consolas, monospace;
}
.tool-args {
  background: #f8fafc;
  color: #334155;
  border-radius: 10px;
  margin-bottom: 12px;
}
.compacted-panel {
  background: #f8fafc;
  color: #94a3b8;
  font-size: 12.5px;
  font-style: italic;
}
.done-panel {
  background: #ecfdf5;
  border-color: #a7f3d0;
  color: #065f46;
  font-size: 14px;
  line-height: 1.6;
  white-space: pre-wrap;
}

/* Chips / files */
.chip-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.file-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #eef1f6;
  transition: box-shadow 0.15s, border-color 0.15s;
}
.file-chip:hover {
  border-color: #dbe4f3;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
}
.file-chip-clickable {
  cursor: pointer;
}
.file-chip-clickable:hover {
  border-color: #93c5fd;
  background: #eff6ff;
}
.file-chip-icon {
  color: #3b82f6;
}
.file-chip-name {
  font-size: 13px;
  color: #334155;
  word-break: break-all;
}

/* Image gallery */
.image-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 14px;
}
.image-card {
  border-radius: 12px;
  overflow: hidden;
  border: 1px solid #eef1f6;
  background: #f8fafc;
}
.image-card img {
  width: 100%;
  height: 160px;
  object-fit: cover;
  display: block;
  cursor: zoom-in;
  transition: transform 0.2s;
}
.image-card img:hover {
  transform: scale(1.03);
}
.image-card-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  font-size: 12px;
  color: #64748b;
}
.image-card-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-right: 8px;
}

/* Stat grid */
.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
}
@media (max-width: 900px) {
  .stat-grid { grid-template-columns: repeat(3, 1fr); }
}
@media (max-width: 640px) {
  .stat-grid { grid-template-columns: repeat(2, 1fr); }
}
.stat-item {
  padding: 12px 14px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #eef1f6;
}
.stat-item-penalty {
  background: #fff7ed;
  border-color: #fed7aa;
}
.stat-label {
  font-size: 12px;
  color: #94a3b8;
  margin-bottom: 4px;
}
.stat-value {
  font-size: 15px;
  font-weight: 600;
  color: #1e293b;
}
.stat-good {
  color: #16a34a;
}
.stat-bad {
  color: #dc2626;
}

.summary-rows {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.summary-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f8fafc;
}
.summary-label {
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}
.summary-label.perf { color: #ea580c; }
.summary-label.warn { color: #dc2626; }
.summary-label.ok { color: #16a34a; }
.summary-value {
  font-size: 13px;
  color: #475569;
  word-break: break-all;
}

.final-score {
  margin-top: 14px;
  display: flex;
  align-items: baseline;
  justify-content: center;
  gap: 12px;
  padding: 14px;
  border-radius: 12px;
  background: linear-gradient(135deg, #fff7ed, #fef3c7);
}
.final-score span {
  font-size: 14px;
  color: #92400e;
}
.final-score strong {
  font-size: 28px;
  color: #d97706;
}

/* Thinking indicator */
.thinking-item .message-body {
  display: flex;
  align-items: center;
}
.marker-dot-loading {
  background: #94a3b8;
}
.spin-icon {
  animation: spin 1s linear infinite;
}
@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
.thinking-text {
  font-size: 13px;
  color: #94a3b8;
  display: flex;
  align-items: center;
}
.thinking-dots {
  display: inline-flex;
  gap: 3px;
}
.thinking-dots i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #94a3b8;
  animation: bounce 1.2s infinite ease-in-out;
}
.thinking-dots i:nth-child(2) { animation-delay: 0.15s; }
.thinking-dots i:nth-child(3) { animation-delay: 0.3s; }
@keyframes bounce {
  0%, 80%, 100% { opacity: 0.3; transform: translateY(0); }
  40% { opacity: 1; transform: translateY(-3px); }
}

/* Image preview dialog */
.preview-dialog :deep(.el-dialog) {
  border-radius: 16px;
}
.preview-dialog-img {
  max-width: 78vw;
  max-height: 78vh;
  border-radius: 8px;
  display: block;
}
.file-preview-body {
  min-height: 220px;
}
.file-preview-alert {
  margin-bottom: 12px;
}
.file-preview-content {
  max-height: 65vh;
  margin: 0;
  padding: 16px;
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #111827;
  color: #e5e7eb;
  font: 13px/1.65 'JetBrains Mono', Consolas, 'Courier New', monospace;
  white-space: pre;
}

/* History drawer */
.history-loading, .history-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 60px 0;
  color: #94a3b8;
  font-size: 13px;
}
.history-error {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 12px 0;
}
.history-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.history-item {
  border: 1px solid #edf0f6;
  border-radius: 12px;
  padding: 12px 14px;
  cursor: pointer;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.history-item:hover {
  border-color: #c7d2fe;
  box-shadow: 0 2px 10px rgba(79, 70, 229, 0.08);
}
.history-item.active {
  border-color: #4f46e5;
  background: #eef2ff;
}
.history-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.history-item-tags {
  display: flex;
  align-items: center;
  gap: 6px;
}
.history-item-time {
  font-size: 11px;
  color: #a3aebc;
}
.history-item-text {
  font-size: 13px;
  color: #334155;
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.history-item-bottom {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 8px;
}
.history-item-score {
  font-size: 12px;
  color: #d97706;
  font-weight: 600;
}

/* Bottom input bar */
.input-bar {
  position: fixed;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  justify-content: center;
  padding: 16px 20px calc(16px + env(safe-area-inset-bottom));
  background: linear-gradient(180deg, rgba(244, 246, 251, 0) 0%, #f4f6fb 40%);
  z-index: 20;
}
.input-inner-wrap {
  width: 100%;
  max-width: 960px;
}
.input-inner {
  display: flex;
  align-items: flex-end;
  gap: 12px;
  background: #fff;
  border-radius: 20px;
  padding: 10px 10px 10px 18px;
  box-shadow: 0 8px 28px rgba(15, 23, 42, 0.1);
  border: 1px solid #edf0f6;
}
.task-input :deep(.el-textarea__inner) {
  box-shadow: none;
  border: none;
  padding: 8px 0;
  font-size: 15px;
  resize: none;
}
.send-btn {
  flex-shrink: 0;
  width: 44px;
  height: 44px;
}
.input-hint {
  text-align: center;
  font-size: 11px;
  color: #a3aebc;
  margin-top: 8px;
}

/* 2026 laboratory workbench visual system */
.app-shell {
  position: relative;
  isolation: isolate;
  padding-bottom: 164px;
  --el-color-primary: var(--lab-teal);
  --el-color-primary-light-3: #42aa9d;
  --el-color-primary-light-5: #79c4ba;
  --el-color-primary-light-7: #b1ded8;
  --el-color-primary-light-9: #e7f5f2;
}
.app-shell::before {
  position: fixed;
  z-index: -2;
  inset: 0;
  content: '';
  background:
    radial-gradient(circle at 78% 6%, rgba(199, 243, 107, 0.13), transparent 25rem),
    radial-gradient(circle at 8% 36%, rgba(15, 143, 127, 0.08), transparent 30rem),
    var(--lab-canvas);
}
.app-shell::after {
  position: fixed;
  z-index: -1;
  inset: 0;
  content: '';
  opacity: 0.32;
  pointer-events: none;
  background-image:
    linear-gradient(rgba(11, 18, 32, 0.035) 1px, transparent 1px),
    linear-gradient(90deg, rgba(11, 18, 32, 0.035) 1px, transparent 1px);
  background-size: 32px 32px;
  mask-image: linear-gradient(to bottom, #000 0, transparent 72%);
}

.app-header {
  color: #f8fafc;
  background: rgba(11, 18, 32, 0.96);
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  box-shadow: 0 14px 40px rgba(11, 18, 32, 0.12);
  backdrop-filter: blur(18px);
}
.header-inner {
  max-width: 1120px;
  min-height: 82px;
  padding: 14px 28px;
}
.brand {
  gap: 13px;
}
.brand-badge {
  position: relative;
  width: 44px;
  height: 44px;
  color: var(--lab-ink);
  background: linear-gradient(145deg, #d9ff8b, #68d5c4);
  border: 1px solid rgba(255, 255, 255, 0.28);
  border-radius: 13px 4px 13px 4px;
  box-shadow: 0 8px 24px rgba(65, 203, 182, 0.2);
}
.brand-badge::after {
  position: absolute;
  right: -4px;
  bottom: -4px;
  width: 9px;
  height: 9px;
  content: '';
  background: var(--lab-lime);
  border: 2px solid var(--lab-ink);
  border-radius: 50%;
}
.brand-text {
  display: grid;
  grid-template-columns: auto 1fr;
  align-items: end;
  column-gap: 10px;
}
.brand-kicker {
  grid-column: 1 / -1;
  color: #7edacb;
  font: 600 9px/1.3 'JetBrains Mono', Consolas, monospace;
  letter-spacing: 0.18em;
}
.brand-text h1 {
  font-size: 21px;
  font-weight: 760;
  letter-spacing: -0.035em;
}
.brand-text p {
  margin-bottom: 2px;
  color: #8d98aa;
  font-size: 11px;
}
.header-tools {
  gap: 7px;
}
.icon-btn {
  width: auto;
  min-width: 38px;
  height: 38px;
  gap: 7px;
  padding: 0 11px;
  color: #cbd5e1;
  background: rgba(255, 255, 255, 0.055);
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 10px;
}
.icon-btn span {
  font-size: 11px;
  font-weight: 650;
}
.connection-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 9px;
  color: #8d98aa;
  background: transparent;
  border: 0;
  cursor: pointer;
  font: 600 9px/1 'JetBrains Mono', Consolas, monospace;
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.connection-pill:hover {
  color: #d7dee9;
}
.connection-pill i,
.run-status i,
.input-privacy i {
  display: inline-block;
  width: 6px;
  height: 6px;
  background: #667085;
  border-radius: 50%;
}
.connection-pill.online {
  color: #a9d8cf;
}
.connection-pill.online i {
  background: var(--lab-lime);
  box-shadow: 0 0 0 3px rgba(199, 243, 107, 0.12);
}
.icon-btn:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.11);
  border-color: rgba(199, 243, 107, 0.38);
}
.lang-toggle {
  padding: 3px;
  margin-left: 2px;
  background: rgba(255, 255, 255, 0.055);
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 10px;
}
.lang-toggle button {
  color: #8d98aa;
  padding: 6px 10px;
  border-radius: 7px;
}
.lang-toggle button:hover:not(:disabled) {
  color: #f8fafc;
}
.lang-toggle button.active {
  color: #082e2a;
  background: #b8ebdf;
  box-shadow: none;
}

.stepper-bar {
  overflow-x: auto;
  background: #101a2b;
  border-top-color: rgba(255, 255, 255, 0.06);
  scrollbar-width: none;
}
.stepper-bar::-webkit-scrollbar {
  display: none;
}
.stepper {
  width: max-content;
  min-width: min(100%, 760px);
  max-width: 1120px;
  padding: 9px 28px 10px;
}
.step {
  flex-direction: row;
  gap: 7px;
}
.step-dot {
  width: 21px;
  height: 21px;
  color: #667085;
  font-size: 10px;
  background: #172235;
  border: 1px solid #344054;
}
.step-label {
  color: #667085;
  font-size: 10px;
  font-weight: 650;
  letter-spacing: 0.02em;
}
.step.done .step-dot {
  color: #062e28;
  background: #7edacb;
  border-color: #7edacb;
}
.step.done .step-label {
  color: #a5b4c8;
}
.step.active .step-dot {
  color: var(--lab-ink);
  background: var(--lab-lime);
  border-color: var(--lab-lime);
  box-shadow: 0 0 0 4px rgba(199, 243, 107, 0.12);
}
.step.active .step-label {
  color: #efffcf;
}
.step-connector {
  height: 1px;
  margin: 0 12px;
  min-width: 24px;
  background: #293548;
}
.step-connector.filled {
  background: #458e84;
}

.app-main {
  padding: 38px 24px 0;
}
.chat-panel {
  max-width: 1080px;
}
.history-banner {
  padding: 10px 14px;
  color: var(--lab-teal-deep);
  background: rgba(255, 255, 255, 0.76);
  border: 1px solid #cfe5df;
  border-radius: 10px;
  box-shadow: 0 7px 24px rgba(11, 18, 32, 0.04);
}
.task-overview {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 28px;
  margin-bottom: 34px;
  padding: 22px 24px;
  background: rgba(251, 252, 250, 0.9);
  border: 1px solid #d8e0dc;
  border-radius: 14px;
  box-shadow: 0 12px 35px rgba(11, 18, 32, 0.055);
  backdrop-filter: blur(12px);
}
.task-overview-copy {
  min-width: 0;
}
.overview-eyebrow {
  display: block;
  margin-bottom: 7px;
  color: var(--lab-teal-deep);
  font: 700 9px/1.3 'JetBrains Mono', Consolas, monospace;
  letter-spacing: 0.14em;
  text-transform: uppercase;
}
.task-overview h2 {
  max-width: 730px;
  margin: 0;
  overflow: hidden;
  color: #17211f;
  font-size: 17px;
  font-weight: 720;
  line-height: 1.45;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.overview-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 7px;
  color: #7b8782;
  font-size: 11px;
}
.overview-meta i {
  width: 3px;
  height: 3px;
  background: #aeb8b3;
  border-radius: 50%;
}
.task-overview-status {
  display: grid;
  flex: 0 0 180px;
  justify-items: end;
}
.run-status {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 9px;
  color: #667085;
  font-size: 10px;
  font-weight: 700;
  background: #f2f4f3;
  border-radius: 7px;
}
.run-status.running {
  color: #176f65;
  background: #e5f4f0;
}
.run-status.running i {
  background: #17a18f;
  box-shadow: 0 0 0 3px rgba(23, 161, 143, 0.13);
  animation: statusPulse 1.8s ease-in-out infinite;
}
.run-status.completed {
  color: #3e6815;
  background: #eef7df;
}
.run-status.completed i {
  background: #75a72e;
}
.run-status.failed {
  color: #a14338;
  background: #faecea;
}
.run-status.failed i {
  background: #c65345;
}
@keyframes statusPulse {
  50% { opacity: 0.45; }
}
.overview-progress {
  width: 180px;
  height: 4px;
  margin-top: 13px;
  overflow: hidden;
  background: #e1e6e3;
  border-radius: 999px;
}
.overview-progress span {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, var(--lab-teal), #8fbd3c);
  border-radius: inherit;
  transition: width 0.35s ease;
}
.task-overview-status small {
  margin-top: 6px;
  color: #929d98;
  font: 9px/1.2 'JetBrains Mono', Consolas, monospace;
}

.empty-state {
  min-height: min(620px, calc(100vh - 260px));
  padding: 72px 20px 90px;
}
.empty-visual {
  position: relative;
  display: grid;
  width: 116px;
  height: 116px;
  margin-bottom: 24px;
  place-items: center;
}
.empty-core {
  position: relative;
  z-index: 2;
  display: grid;
  width: 56px;
  height: 56px;
  color: var(--lab-ink);
  font-size: 25px;
  background: linear-gradient(145deg, var(--lab-lime), #68d5c4);
  border: 6px solid rgba(255, 255, 255, 0.84);
  border-radius: 18px 6px 18px 6px;
  box-shadow: 0 16px 38px rgba(15, 143, 127, 0.2);
  place-items: center;
}
.empty-orbit {
  position: absolute;
  border: 1px solid rgba(15, 143, 127, 0.25);
  border-radius: 50%;
  transform: rotate(-24deg);
}
.empty-orbit::after {
  position: absolute;
  width: 8px;
  height: 8px;
  content: '';
  background: var(--lab-teal);
  border: 3px solid var(--lab-canvas);
  border-radius: 50%;
}
.empty-orbit-one {
  inset: 10px 0;
}
.empty-orbit-one::after {
  top: 5px;
  right: 16px;
}
.empty-orbit-two {
  inset: 0 18px;
  transform: rotate(52deg);
}
.empty-orbit-two::after {
  right: 6px;
  bottom: 11px;
  background: #8bb533;
}
.empty-badge {
  padding: 5px 9px;
  color: var(--lab-teal-deep);
  font: 700 10px/1 'JetBrains Mono', Consolas, monospace;
  letter-spacing: 0.12em;
  background: #e1f2ed;
  border-radius: 4px;
}
.empty-title {
  margin: 15px 0 8px;
  color: var(--lab-ink);
  font-size: clamp(25px, 3vw, 36px);
  font-weight: 760;
  letter-spacing: -0.04em;
}
.empty-desc {
  max-width: 560px;
  color: #667085;
  font-size: 14px;
}
.value-strip {
  display: flex;
  align-items: center;
  gap: 13px;
  margin-top: 27px;
  padding: 10px 15px;
  color: #667085;
  background: rgba(255, 255, 255, 0.55);
  border: 1px solid #dfe5e2;
  border-radius: 9px;
}
.value-strip span {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 10px;
  font-weight: 650;
  white-space: nowrap;
}
.value-strip b {
  color: var(--lab-teal);
  font: 700 9px/1 'JetBrains Mono', Consolas, monospace;
}
.value-strip > i {
  width: 18px;
  height: 1px;
  background: #c9d2ce;
}
.example-block {
  max-width: 820px;
  margin-top: 36px;
}
.example-label {
  margin-bottom: 12px;
  color: #89928e;
  font: 650 10px/1.4 'JetBrains Mono', Consolas, monospace;
  letter-spacing: 0.11em;
  text-transform: uppercase;
}
.example-chips {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
}
.example-chip {
  position: relative;
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 7px 12px;
  min-height: 96px;
  padding: 16px 17px;
  color: #344054;
  font-size: 13px;
  line-height: 1.55;
  background: rgba(251, 252, 250, 0.86);
  border: 1px solid #dce3df;
  border-radius: 12px;
  box-shadow: 0 8px 26px rgba(11, 18, 32, 0.04);
}
.example-chip::before {
  display: none;
}
.example-index {
  position: absolute;
  top: 14px;
  right: 15px;
  color: #c4ccc8;
  font: 700 10px/1 'JetBrains Mono', Consolas, monospace;
}
.example-chip small {
  grid-column: 1 / -1;
  color: var(--lab-teal-deep);
  font: 700 9px/1 'JetBrains Mono', Consolas, monospace;
  letter-spacing: 0.1em;
  text-transform: uppercase;
}
.example-chip > span:last-of-type {
  align-self: center;
}
.example-chip > .el-icon {
  align-self: end;
  color: #8a9691;
  transition: transform 0.18s ease, color 0.18s ease;
}
.example-chip:hover > .el-icon {
  color: var(--lab-teal);
  transform: translateX(3px);
}
.example-chip:hover {
  background: #fff;
  border-color: #83bdb4;
  box-shadow: 0 14px 34px rgba(11, 18, 32, 0.08);
  transform: translateY(-2px);
}

.message-item {
  gap: 18px;
  padding-bottom: 32px;
}
.marker-dot {
  width: 36px;
  height: 36px;
  color: var(--accent, #475467);
  font-size: 15px;
  background: var(--lab-paper);
  border: 1px solid color-mix(in srgb, var(--accent, #475467) 38%, #d8dfdc);
  box-shadow: 0 0 0 5px var(--lab-canvas), 0 8px 20px rgba(11, 18, 32, 0.08);
}
.rail-line {
  width: 1px;
  margin-top: 6px;
  background: linear-gradient(#cbd5d0 75%, transparent);
}
.message-body {
  padding-top: 5px;
}
.message-head {
  margin: 0 0 10px;
}
.message-title {
  color: #26322f;
  font-size: 14px;
  font-weight: 720;
}
.message-time {
  margin-left: auto;
  color: #98a29e;
  font: 10px/1.4 'JetBrains Mono', Consolas, monospace;
}
.attempt-badge {
  color: color-mix(in srgb, var(--accent, #475467) 84%, #111827);
  background: color-mix(in srgb, var(--accent, #475467) 9%, #fff);
  border: 1px solid color-mix(in srgb, var(--accent, #475467) 20%, #e5e7eb);
  font-size: 10px;
  letter-spacing: 0.02em;
}
.panel {
  padding: 18px 20px;
  background: rgba(251, 252, 250, 0.92);
  border-color: #dfe5e2;
  border-radius: 12px;
  box-shadow: 0 10px 30px rgba(11, 18, 32, 0.045);
}
.user-panel {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 19px 21px;
  background: #fff;
  border-left: 3px solid var(--lab-teal);
}
.user-panel-mark {
  color: var(--lab-teal);
  font: 700 24px/1 monospace;
}
.user-input-text {
  margin: 0;
  color: #26322f;
  font-size: 15px;
  line-height: 1.7;
}
.panel-subtitle,
.panel-subtitle-plain {
  color: #344054;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.01em;
}
.code-panel {
  background: #0b1220;
  border-color: #202b3c;
  box-shadow: 0 16px 36px rgba(11, 18, 32, 0.13);
}
.code-toolbar {
  min-height: 42px;
  padding: 9px 15px;
  background: #111b2c;
  border-color: #263246;
}
.code-toolbar::before {
  width: 7px;
  height: 7px;
  margin-right: 1px;
  content: '';
  background: #67d4c2;
  border-radius: 50%;
  box-shadow: 13px 0 #c7f36b, 26px 0 #f0b35a;
}
.code-lang {
  margin-right: auto;
  margin-left: 35px;
  color: #98a7bc;
  font-size: 10px;
  font-weight: 650;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.code-block {
  color: #dbe7e5;
  font-size: 13px;
  line-height: 1.72;
  scrollbar-color: #344054 transparent;
}
.copy-btn {
  color: #98a7bc;
}
.copy-btn:hover {
  color: #d9ff8b;
}
.check-panel {
  padding: 16px 18px;
  border-left-width: 3px;
}
.check-panel-pass {
  background: #f2faf6;
  border-color: #b8ded1;
  border-left-color: #24a37f;
}
.check-panel-fail {
  background: #fff9ee;
  border-color: #ead9b8;
  border-left-color: #d99a35;
}
.check-summary {
  flex-wrap: wrap;
  font-size: 12px;
}
.check-panel-pass .check-summary {
  color: #13745e;
}
.check-panel-fail .check-summary {
  color: #9a6313;
}
.check-detail,
.diagnostic-card,
.syntax-doc-item {
  background: rgba(255, 255, 255, 0.68);
  border-radius: 8px;
}
.diagnostic-card {
  border-color: #ead9b8;
}
.repair-panel-pass {
  background: #f1f8f8;
  border-color: #b9d9d7;
  border-left: 3px solid #258f89;
}
.repair-panel-pass .check-summary {
  color: #126c67;
}
.workflow-end-panel {
  padding: 20px;
  border-left-width: 4px;
}
.workflow-end-success {
  background: #eff9f4;
  border-color: #add8c7;
  border-left-color: #12906c;
}
.final-score {
  justify-content: space-between;
  padding: 18px 20px;
  background: #101a2b;
  border: 1px solid #263548;
  border-radius: 10px;
}
.final-score span {
  color: #a7b2c3;
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.final-score strong {
  color: var(--lab-lime);
  font: 700 32px/1 'JetBrains Mono', Consolas, monospace;
}
.stat-grid {
  gap: 10px;
}
.stat-item {
  background: #f4f7f5;
  border-color: #e0e6e3;
  border-radius: 8px;
}
.summary-row {
  background: #f4f7f5;
  border: 1px solid #e5e9e7;
  border-radius: 8px;
}
.file-chip {
  background: #f4f7f5;
  border-color: #dfe5e2;
  border-radius: 8px;
}
.file-chip-icon {
  color: var(--lab-teal);
}
.image-card {
  border-color: #dfe5e2;
  border-radius: 10px;
}

.input-bar {
  padding: 32px 20px calc(18px + env(safe-area-inset-bottom));
  background: linear-gradient(180deg, rgba(241, 244, 241, 0), rgba(241, 244, 241, 0.95) 28%, #f1f4f1 62%);
}
.input-inner-wrap {
  max-width: 920px;
}
.input-inner {
  gap: 10px;
  padding: 8px 8px 8px 18px;
  background: rgba(255, 255, 255, 0.94);
  border: 1px solid #cfd8d4;
  border-radius: 15px;
  box-shadow: 0 18px 55px rgba(11, 18, 32, 0.14), 0 2px 7px rgba(11, 18, 32, 0.04);
  backdrop-filter: blur(16px);
}
.input-inner:focus-within {
  border-color: #77b7ad;
  box-shadow: 0 20px 58px rgba(11, 18, 32, 0.16), 0 0 0 3px rgba(15, 143, 127, 0.09);
}
.task-input :deep(.el-textarea__inner) {
  color: #1d2926;
  background: transparent;
  font-size: 14px;
  line-height: 1.6;
}
.task-input :deep(.el-textarea__inner::placeholder) {
  color: #98a29e;
}
.send-btn {
  width: 48px;
  height: 48px;
  color: #eaffc0;
  background: var(--lab-ink);
  border-color: var(--lab-ink);
  border-radius: 11px;
}
.send-btn:hover,
.send-btn:focus {
  color: var(--lab-ink);
  background: var(--lab-lime);
  border-color: var(--lab-lime);
}
.input-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 0 4px;
  margin-top: 8px;
  color: #929d98;
  font: 10px/1.4 'JetBrains Mono', Consolas, monospace;
  letter-spacing: 0.04em;
}
.input-privacy {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.input-privacy i {
  background: #67a89d;
}
.history-item {
  background: #fbfcfa;
  border-color: #dfe5e2;
  border-radius: 10px;
}
.history-item:hover {
  border-color: #83bdb4;
  box-shadow: 0 9px 24px rgba(11, 18, 32, 0.07);
}
.history-item.active {
  background: #edf7f4;
  border-color: var(--lab-teal);
}

@media (max-width: 820px) {
  .header-inner {
    min-height: auto;
    padding: 12px 18px;
  }
  .brand-text p {
    display: none;
  }
  .brand-text {
    display: block;
  }
  .brand-kicker {
    display: block;
  }
  .example-chips {
    grid-template-columns: 1fr;
  }
  .example-chip {
    min-height: 0;
  }
  .empty-state {
    padding-top: 46px;
  }
  .task-overview {
    align-items: flex-start;
  }
  .task-overview h2 {
    white-space: normal;
  }
}

@media (max-width: 620px) {
  .app-shell {
    padding-bottom: 154px;
  }
  .header-inner {
    gap: 10px;
  }
  .brand-badge {
    width: 38px;
    height: 38px;
  }
  .brand-kicker {
    display: none;
  }
  .brand-text h1 {
    font-size: 18px;
  }
  .header-tools {
    width: 100%;
  }
  .connection-pill,
  .icon-btn span {
    display: none;
  }
  .icon-btn {
    width: 38px;
    padding: 0;
  }
  .engine-toggle {
    margin-left: auto;
  }
  .stepper {
    padding-inline: 18px;
  }
  .app-main {
    padding: 28px 14px 0;
  }
  .task-overview {
    display: block;
    margin-bottom: 26px;
    padding: 18px;
  }
  .task-overview-status {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-top: 15px;
  }
  .overview-progress {
    flex: 1;
    width: auto;
    margin: 0;
  }
  .task-overview-status small {
    display: none;
  }
  .value-strip {
    display: grid;
    grid-template-columns: 1fr 1fr;
    width: 100%;
    max-width: 330px;
  }
  .value-strip > i {
    display: none;
  }
  .message-item {
    gap: 11px;
    padding-bottom: 24px;
  }
  .marker-dot {
    width: 30px;
    height: 30px;
    font-size: 13px;
    box-shadow: 0 0 0 4px var(--lab-canvas), 0 5px 14px rgba(11, 18, 32, 0.08);
  }
  .message-head {
    flex-wrap: wrap;
  }
  .message-time {
    width: 100%;
    margin-left: 0;
  }
  .panel {
    padding: 15px;
  }
  .code-panel {
    padding: 0;
  }
  .stat-grid {
    grid-template-columns: 1fr 1fr;
  }
  .summary-row {
    display: block;
  }
  .summary-label {
    display: block;
    margin-bottom: 3px;
  }
  .input-bar {
    padding-inline: 12px;
  }
  .input-inner {
    padding-left: 14px;
    border-radius: 13px;
  }
  .input-meta {
    justify-content: center;
  }
  .input-privacy {
    display: none;
  }
}
</style>
