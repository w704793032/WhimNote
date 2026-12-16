import type { AiDocumentMeta } from '../types';
import { Modal, Spinner } from './common';
import { Icon } from './Icon';

interface AiPreviewModalProps {
  loading: boolean;
  html: string | null;
  error: string | null;
  meta: AiDocumentMeta | null;
  filename: string | null;
  downloading: boolean;
  onClose: () => void;
  onRegenerate: () => void;
  onRetry: () => void;
  onDownload: () => void;
  onDownloadStandard: () => void;
}

export function AiPreviewModal({
  loading,
  html,
  error,
  meta,
  filename,
  downloading,
  onClose,
  onRegenerate,
  onRetry,
  onDownload,
  onDownloadStandard,
}: AiPreviewModalProps) {
  const busy = loading || downloading;

  const footer = error ? (
    <>
      <button type="button" className="btn btn-ghost" onClick={onClose}>
        关闭
      </button>
      <button type="button" className="btn btn-soft" onClick={onDownloadStandard}>
        <Icon name="download" size={14} />
        用标准排版下载
      </button>
      <button type="button" className="btn btn-primary" onClick={onRetry}>
        <Icon name="refresh" size={14} />
        重试 AI 排版
      </button>
    </>
  ) : (
    <>
      <button type="button" className="btn btn-ghost" onClick={onClose} disabled={downloading}>
        关闭
      </button>
      <button
        type="button"
        className="btn btn-soft"
        onClick={onRegenerate}
        disabled={busy}
        title="让大模型重新编排一版（会覆盖当前缓存）"
      >
        {loading ? (
          <>
            <Spinner size={13} />
            生成中…
          </>
        ) : (
          <>
            <Icon name="refresh" size={14} />
            重新生成
          </>
        )}
      </button>
      <button
        type="button"
        className="btn btn-primary"
        onClick={onDownload}
        disabled={busy || !html}
        title={html ? '下载当前 AI 排版 HTML（含内嵌图片与原始记录）' : '等待排版完成'}
      >
        {downloading ? (
          <>
            <Spinner size={14} />
            {meta?.cached ? '导出中…' : '排版并导出中…'}
          </>
        ) : (
          <>
            <Icon name="download" size={14} />
            下载 HTML
          </>
        )}
      </button>
    </>
  );

  return (
    <Modal
      title="AI 排版预览"
      size="lg"
      closable={!downloading}
      onClose={onClose}
      description={
        <span className="ai-modal-desc">
          大模型根据纪要与原始记录重新编排内容与标签页；配图、原始记录、灯箱与打印由 WhimNote 统一负责，下载前可在此完整预览。
        </span>
      }
      footer={footer}
    >
      {loading && (
        <div className="ai-preview-loading" role="status" aria-live="polite">
          <span className="ai-preview-loading-icon">
            <Icon name="sparkle" size={22} />
          </span>
          <strong>大模型正在排版…</strong>
          <p>正在阅读纪要、原始记录与配图，按内容类型重新组织标签页与版式；通常需要十几到几十秒。</p>
          <p className="ai-preview-loading-hint">可以先关闭弹窗继续处理其他事情，稍后再点「AI 排版」；同版本内容会复用已生成的排版，不会重复消耗调用。</p>
        </div>
      )}
      {!loading && error && (
        <div className="ai-preview-error" role="alert">
          <span className="ai-preview-error-icon">
            <Icon name="alert" size={20} />
          </span>
          <strong>AI 排版没有成功</strong>
          <p>{error}</p>
          <p className="ai-preview-error-hint">
            标准排版内容与配图完全一致，只是版式固定；关闭弹窗后也可随时点「导出 HTML」下载标准版。
          </p>
        </div>
      )}
      {!loading && !error && html && (
        <>
          <div className="ai-preview-meta">
            <span className="ai-preview-chip is-primary">
              AI 编排 · {meta?.layout_label || '自定义'}
            </span>
            {meta?.tabs && meta.tabs.length > 0 && (
              <span className="ai-preview-chip">
                标签页：{meta.tabs.join(' / ')} / 配图 / 原始记录
              </span>
            )}
            {meta?.cached && <span className="ai-preview-chip is-muted">复用已生成排版</span>}
            {filename && (
              <span className="ai-preview-filename" title={filename}>
                {filename}
              </span>
            )}
          </div>
          <iframe
            className="ai-preview-frame"
            title="AI 排版预览"
            srcDoc={html}
            sandbox="allow-scripts allow-modals"
          />
          <p className="ai-preview-tip">
            预览内容与下载的 HTML 一致（图片已内嵌、可离线打开）；若期间新增了记录，下载时会自动重新排版。
          </p>
        </>
      )}
    </Modal>
  );
}