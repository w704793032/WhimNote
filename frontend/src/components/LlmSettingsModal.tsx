import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api';
import type {
  AppConfig,
  DiagnosticCheck,
  Diagnostics,
  LlmSettings,
  LlmSettingsUpdate,
  LlmTestResult,
  NotifyFn,
} from '../types';
import { Icon } from './Icon';
import { Modal, Spinner } from './common';

interface LlmSettingsModalProps {
  open: boolean;
  notify: NotifyFn;
  onClose: () => void;
  onSaved: (settings: LlmSettings) => void;
  /** v0.6：用于展示助理能力（tasks/amap/smtp/tool_calling 等）与配置概要。 */
  config?: AppConfig | null;
}

const FALLBACK_SETTINGS: LlmSettings = {
  base_url: '',
  api_key_masked: '',
  has_api_key: false,
  model_fast: '',
  model_strong: '',
  mock: false,
  supports_images: false,
  min_summary_records: 3,
  context_window: 64000,
  summary_preference: '',
};

function testResultText(result: LlmTestResult): string {
  if (!result.ok) return '连接失败：' + (result.error || '未知错误');
  const parts = ['连接成功'];
  if (result.model) parts.push('模型 ' + result.model);
  if (typeof result.latency_ms === 'number' && Number.isFinite(result.latency_ms)) {
    parts.push(Math.round(result.latency_ms) + ' ms');
  }
  return parts.join(' · ');
}

type DiagnosticTone = 'ok' | 'warn' | 'error';

const DIAGNOSTIC_TONE_TEXT: Record<DiagnosticTone, string> = {
  ok: '正常',
  warn: '注意',
  error: '错误',
};

function diagnosticTone(check: DiagnosticCheck): DiagnosticTone {
  if (check.ok) return 'ok';
  const severity = String(check.severity ?? '').toLowerCase();
  if (severity === 'warn' || severity === 'warning' || severity === 'info') return 'warn';
  return 'error';
}

export function LlmSettingsModal({ open, notify, onClose, onSaved, config }: LlmSettingsModalProps) {
  const [reloadNonce, setReloadNonce] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [settings, setSettings] = useState<LlmSettings>(FALLBACK_SETTINGS);

  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [modelFast, setModelFast] = useState('');
  const [modelStrong, setModelStrong] = useState('');
  const [mock, setMock] = useState(false);
  const [supportsImages, setSupportsImages] = useState(false);
  const [contextWindow, setContextWindow] = useState('64000');
  const [summaryPreference, setSummaryPreference] = useState('');
  const [diagnostics, setDiagnostics] = useState<Diagnostics | null>(null);
  const [diagnosticsLoading, setDiagnosticsLoading] = useState(false);
  const [diagNonce, setDiagNonce] = useState(0);

  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<LlmTestResult | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setLoadError(null);
    setFormError(null);
    setTestResult(null);
    setApiKey('');
    void (async () => {
      try {
        const loaded = await api.getLlmSettings();
        if (cancelled) return;
        setSettings(loaded);
        setBaseUrl(loaded.base_url ?? '');
        setModelFast(loaded.model_fast ?? '');
        setModelStrong(loaded.model_strong ?? '');
        setMock(Boolean(loaded.mock));
        setSupportsImages(Boolean(loaded.supports_images));
        setContextWindow(String(loaded.context_window ?? 64000));
        setSummaryPreference(loaded.summary_preference ?? '');
      } catch (loadFailure) {
        if (!cancelled) setLoadError(errorMessage(loadFailure));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, reloadNonce]);

  // 诊断清单独立加载：失败静默降级（不显示错误、不阻塞设置表单）。
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setDiagnostics(null);
    setDiagnosticsLoading(true);
    void (async () => {
      try {
        const loaded = await api.getDiagnostics();
        if (!cancelled) setDiagnostics(loaded);
      } catch {
        // 诊断不可用时静默降级。
      } finally {
        if (!cancelled) setDiagnosticsLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, diagNonce]);

  if (!open) return null;

  const busy = loading || saving || testing;

  const handleSave = async () => {
    if (busy) return;
    const parsedWindow = Number(contextWindow.trim());
    if (!Number.isInteger(parsedWindow) || parsedWindow < 1024 || parsedWindow > 1_000_000) {
      const message = '上下文窗口需为 1024–1,000,000 之间的整数。';
      setFormError(message);
      notify(message, 'error');
      return;
    }
    const preference = summaryPreference.trim();
    if (preference.length > 2000) {
      const message = '总结偏好最多 2000 字。';
      setFormError(message);
      notify(message, 'error');
      return;
    }
    setSaving(true);
    setFormError(null);
    setTestResult(null);
    try {
      const payload: LlmSettingsUpdate = {
        base_url: baseUrl.trim(),
        model_fast: modelFast.trim(),
        model_strong: modelStrong.trim(),
        mock,
        supports_images: supportsImages,
        context_window: parsedWindow,
        summary_preference: preference,
      };
      const trimmedKey = apiKey.trim();
      if (trimmedKey.length > 0) payload.api_key = trimmedKey;
      const saved = await api.updateLlmSettings(payload);
      setSettings(saved);
      setBaseUrl(saved.base_url ?? '');
      setModelFast(saved.model_fast ?? '');
      setModelStrong(saved.model_strong ?? '');
      setMock(Boolean(saved.mock));
      setSupportsImages(Boolean(saved.supports_images));
      setContextWindow(String(saved.context_window ?? parsedWindow));
      setSummaryPreference(saved.summary_preference ?? preference);
      setApiKey('');
      notify('大模型配置已保存。', 'success');
      onSaved(saved);
      onClose();
    } catch (saveFailure) {
      const message = errorMessage(saveFailure);
      setFormError(message);
      notify(message, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async () => {
    if (busy) return;
    setTesting(true);
    setTestResult(null);
    setFormError(null);
    try {
      const result = await api.testLlmSettings();
      setTestResult(result);
      notify(testResultText(result), result.ok ? 'success' : 'error');
    } catch (testFailure) {
      const message = errorMessage(testFailure);
      setTestResult({ ok: false, error: message });
      notify('连接失败：' + message, 'error');
    } finally {
      setTesting(false);
    }
  };

  const keyPlaceholder = settings.has_api_key ? '已配置，留空保持不变' : '输入 API Key';
  const maskedKey =
    settings.api_key_masked && settings.api_key_masked.trim()
      ? settings.api_key_masked
      : '****';
  const diagnosticChecks =
    diagnostics && Array.isArray(diagnostics.checks) ? diagnostics.checks.filter(Boolean) : [];
  const diagnosticIssues = diagnosticChecks.filter((check) => !check.ok).length;
  const diagnosticsOk = Boolean(diagnostics?.ok) && diagnosticIssues === 0;
  const caps = config?.capabilities ?? null;
  const capabilityItems: { label: string; ok: boolean; onText: string; offText: string }[] = [
    { label: '助理核心', ok: Boolean(caps?.agent_core), onText: '可用', offText: '未启用' },
    { label: '任务与承诺', ok: Boolean(caps?.tasks), onText: '可用', offText: '未启用' },
    { label: '提醒', ok: Boolean(caps?.reminders), onText: '可用', offText: '未启用' },
    { label: '日程', ok: Boolean(caps?.calendar), onText: '可用', offText: '未启用' },
    { label: '长期记忆', ok: Boolean(caps?.memory), onText: '可用', offText: '未启用' },
    { label: '带引用回忆', ok: Boolean(caps?.recall), onText: '可用', offText: '未启用' },
    { label: '行程', ok: Boolean(caps?.trips), onText: '可用', offText: '未启用' },
    { label: '简报与回顾', ok: Boolean(caps?.briefing), onText: '可用', offText: '未启用' },
    { label: '工具调用', ok: Boolean(caps?.tool_calling), onText: '已启用', offText: '未启用（将降级）' },
    { label: '高德地图 Amap', ok: Boolean(caps?.amap), onText: '已配置', offText: '未配置（行程用估算降级）' },
    { label: '提醒邮件 SMTP', ok: Boolean(caps?.smtp), onText: '已配置', offText: '未配置（仅站内提醒）' },
  ];

  return (
    <Modal
      title="大模型设置"
      description="配置 OpenAI 兼容接口；API Key 只保存在本机后端，不会写回前端页面。"
      closable={!saving && !testing}
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            className="btn btn-soft settings-test-btn"
            onClick={() => void handleTest()}
            disabled={busy || Boolean(loadError)}
          >
            {testing ? (
              <>
                <Spinner size={13} />
                测试中…
              </>
            ) : (
              <>
                <Icon name="check" size={14} />
                测试连接
              </>
            )}
          </button>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            关闭
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => void handleSave()}
            disabled={busy || Boolean(loadError)}
          >
            {saving ? (
              <>
                <Spinner size={13} />
                保存中…
              </>
            ) : (
              '保存'
            )}
          </button>
        </>
      }
    >
      {loading ? (
        <div className="settings-loading">
          <Spinner size={16} />
          <span>正在读取配置…</span>
        </div>
      ) : loadError ? (
        <div className="settings-load-error">
          <div className="form-error" role="alert">
            <Icon name="alert" size={14} />
            <span>{loadError}</span>
          </div>
          <button
            type="button"
            className="btn btn-soft btn-sm"
            onClick={() => setReloadNonce((value) => value + 1)}
          >
            <Icon name="refresh" size={13} />
            重新加载
          </button>
        </div>
      ) : (
        <form
          className="settings-form"
          onSubmit={(event) => {
            event.preventDefault();
            void handleSave();
          }}
        >
          <div className="settings-field">
            <label className="field-label" htmlFor="llm-base-url">
              Base URL
            </label>
            <input
              id="llm-base-url"
              className="input"
              value={baseUrl}
              spellCheck={false}
              autoComplete="off"
              placeholder="https://api.openai.com/v1"
              disabled={saving}
              onChange={(event) => setBaseUrl(event.target.value)}
            />
            <p className="settings-hint">OpenAI 兼容接口地址；留空时使用服务端默认地址。</p>
          </div>

          <div className="settings-field">
            <label className="field-label" htmlFor="llm-api-key">
              API Key
            </label>
            <input
              id="llm-api-key"
              className="input"
              type="password"
              value={apiKey}
              autoComplete="new-password"
              spellCheck={false}
              placeholder={keyPlaceholder}
              disabled={saving}
              onChange={(event) => setApiKey(event.target.value)}
            />
            <p className="settings-hint">
              {settings.has_api_key
                ? '当前已配置：' + maskedKey + '；留空将保持原值。'
                : '尚未配置 API Key；Mock 模式下可以不配置。'}
            </p>
          </div>

          <div className="settings-grid">
            <div className="settings-field">
              <label className="field-label" htmlFor="llm-model-fast">
                快速模型
              </label>
              <input
                id="llm-model-fast"
                className="input"
                value={modelFast}
                spellCheck={false}
                autoComplete="off"
                placeholder="model_fast"
                disabled={saving}
                onChange={(event) => setModelFast(event.target.value)}
              />
            </div>
            <div className="settings-field">
              <label className="field-label" htmlFor="llm-model-strong">
                总结模型
              </label>
              <input
                id="llm-model-strong"
                className="input"
                value={modelStrong}
                spellCheck={false}
                autoComplete="off"
                placeholder="model_strong"
                disabled={saving}
                onChange={(event) => setModelStrong(event.target.value)}
              />
            </div>

          </div>

          <div className="settings-field">
            <label className="field-label" htmlFor="llm-context-window">
              上下文窗口（tokens）
            </label>
            <input
              id="llm-context-window"
              className="input settings-number-input"
              type="number"
              inputMode="numeric"
              min={1024}
              max={1000000}
              step={1}
              value={contextWindow}
              disabled={saving}
              onChange={(event) => setContextWindow(event.target.value)}
            />
            <p className="settings-hint">
              用于估算总结的上下文预算（1024–1,000,000，默认 64000）；超过预算的会话会自动走分层总结。
            </p>
          </div>

          <div className="settings-field">
            <label className="field-label" htmlFor="llm-summary-preference">
              总结偏好（可选）
            </label>
            <textarea
              id="llm-summary-preference"
              className="textarea settings-preference"
              rows={4}
              maxLength={2000}
              value={summaryPreference}
              disabled={saving}
              placeholder="例如：优先提炼决策与待办，语气简洁；重点关注风险与时间节点。"
              onChange={(event) => setSummaryPreference(event.target.value)}
            />
            <p className="settings-hint">
              只影响总结的表达方式与关注重点，不会改变 JSON 结构、事实与来源规则；留空即可清除。最多 2000 字。
              <span className="settings-count">
                {summaryPreference.length}/2000
              </span>
            </p>
          </div>

          <div className="settings-field">
            <span className="field-label">模型能力</span>
            <div className="capability-options" role="radiogroup" aria-label="模型能力">
              <label className={'capability-option' + (!supportsImages ? ' is-active' : '')}>
                <input
                  type="radio"
                  name="model-capability"
                  checked={!supportsImages}
                  disabled={saving}
                  onChange={() => setSupportsImages(false)}
                />
                <span className="capability-option-text">
                  <strong>仅文本</strong>
                  <em>只允许文字和文档附件，图片上传会被拒绝</em>
                </span>
              </label>
              <label className={'capability-option' + (supportsImages ? ' is-active' : '')}>
                <input
                  type="radio"
                  name="model-capability"
                  checked={supportsImages}
                  disabled={saving}
                  onChange={() => setSupportsImages(true)}
                />
                <span className="capability-option-text">
                  <strong>文本 + 图片</strong>
                  <em>允许上传图片附件；图片视觉理解在 M2 接入</em>
                </span>
              </label>
            </div>
            <p className="settings-hint">只有选择「文本 + 图片」后才允许上传图片；图片会保存到记录中并显示在时间线。</p>
          </div>

          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={mock}
              disabled={saving}
              onChange={(event) => setMock(event.target.checked)}
            />
            <span className="settings-toggle-text">
              <span className="settings-toggle-label">Mock 模式</span>
              <span className="settings-toggle-desc">
                开启后不调用真实大模型，只生成占位总结，便于离线演示。
              </span>
            </span>
          </label>

          {testResult && (
            <div
              className={'settings-test-result' + (testResult.ok ? ' is-ok' : ' is-error')}
              role="status"
            >
              <Icon name={testResult.ok ? 'check' : 'alert'} size={14} />
              <span>{testResultText(testResult)}</span>
            </div>
          )}

          {formError && (
            <div className="form-error" role="alert">
              <Icon name="alert" size={14} />
              <span>{formError}</span>
            </div>
          )}

          <p className="settings-footnote">
            「测试连接」使用已保存的配置；至少 {settings.min_summary_records || 3} 条记录后才能生成总结。
          </p>

          {config ? (
            <section className="v06-cap-panel" aria-label="助理能力与配置">
              <div className="v06-cap-head">
                <span className="diagnostics-title">
                  <Icon name="sparkle" size={14} />
                  助理能力与配置
                </span>
                <span className="v06-hint">仅显示是否可用，不回传密钥</span>
              </div>
              <div className="v06-cap-grid">
                {capabilityItems.map((item) => (
                  <span
                    key={item.label}
                    className={item.ok ? 'v06-cap-item is-on' : 'v06-cap-item is-off'}
                    title={item.ok ? item.onText : item.offText}
                  >
                    <span className="v06-cap-dot" aria-hidden="true" />
                    <span className="v06-cap-label">{item.label}</span>
                    <span className="v06-cap-state">{item.ok ? item.onText : item.offText}</span>
                  </span>
                ))}
              </div>
              <p className="v06-hint v06-cap-note">
                Amap / SMTP 密钥只在服务端 .env 配置；此处只读展示。当前时区{' '}
                {config.assistant?.timezone || '本地'} · 简报时间 {config.assistant?.brief_time || '08:00'}。
              </p>
            </section>
          ) : null}

          {(diagnosticsLoading || diagnostics) && (
            <section className="diagnostics-panel" aria-label="系统诊断">
              <div className="diagnostics-head">
                <span className="diagnostics-title">
                  <Icon name="shield" size={14} />
                  系统诊断
                  {diagnostics?.version && (
                    <span className="diagnostics-version">v{diagnostics.version}</span>
                  )}
                </span>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm diagnostics-refresh"
                  onClick={() => setDiagNonce((value) => value + 1)}
                  disabled={diagnosticsLoading}
                  title="重新检查系统"
                >
                  {diagnosticsLoading ? <Spinner size={12} /> : <Icon name="refresh" size={12} />}
                  刷新
                </button>
              </div>
              {diagnosticsLoading && !diagnostics ? (
                <p className="diagnostics-loading">
                  <Spinner size={13} />
                  正在检查系统…
                </p>
              ) : diagnostics ? (
                <>
                  <div className={`diagnostics-overall ${diagnosticsOk ? 'is-ok' : 'is-warn'}`}>
                    <Icon name={diagnosticsOk ? 'check' : 'alert'} size={13} />
                    <span>
                      {diagnosticsOk
                        ? '系统检查正常'
                        : diagnosticIssues > 0
                          ? `有 ${diagnosticIssues} 项需要关注`
                          : '系统诊断存在提示项'}
                    </span>
                  </div>
                  {diagnosticChecks.length > 0 && (
                    <ul className="diagnostics-list">
                      {diagnosticChecks.map((check, index) => {
                        const tone = diagnosticTone(check);
                        return (
                          <li className={`diagnostics-item is-${tone}`} key={`${check.name}-${index}`}>
                            <span className={`diagnostics-status is-${tone}`}>
                              <Icon name={tone === 'ok' ? 'check' : 'alert'} size={11} />
                              {DIAGNOSTIC_TONE_TEXT[tone]}
                            </span>
                            <span className="diagnostics-item-text">
                              <span className="diagnostics-name">{check.name}</span>
                              {check.message && (
                                <span className="diagnostics-message">{check.message}</span>
                              )}
                              {check.hint && <span className="diagnostics-hint">{check.hint}</span>}
                            </span>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </>
              ) : null}
            </section>
          )}

          <button type="submit" className="visually-hidden" tabIndex={-1} aria-hidden="true">
            保存
          </button>
        </form>
      )}
    </Modal>
  );
}
