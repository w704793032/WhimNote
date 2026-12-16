import { useEffect, useState } from 'react';
import { api, errorMessage } from '../api';
import type { LlmSettings, LlmSettingsUpdate, LlmTestResult, NotifyFn } from '../types';
import { Icon } from './Icon';
import { Modal, Spinner } from './common';

interface LlmSettingsModalProps {
  open: boolean;
  notify: NotifyFn;
  onClose: () => void;
  onSaved: (settings: LlmSettings) => void;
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

export function LlmSettingsModal({ open, notify, onClose, onSaved }: LlmSettingsModalProps) {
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

  if (!open) return null;

  const busy = loading || saving || testing;

  const handleSave = async () => {
    if (busy) return;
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

          <button type="submit" className="visually-hidden" tabIndex={-1} aria-hidden="true">
            保存
          </button>
        </form>
      )}
    </Modal>
  );
}
