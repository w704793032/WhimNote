import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api';
import { Icon } from './Icon';
import { Spinner } from './common';

interface ImagePreviewProps {
  /** 本地待发送文件（粘贴/选择后尚未上传）。 */
  file?: File;
  /** 已上传附件的 id（时间线预览用）。 */
  attachmentId?: string;
  alt: string;
  size?: 'sm' | 'md' | 'lg';
}

export function ImagePreview({ file, attachmentId, alt, size = 'sm' }: ImagePreviewProps) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    let objectUrl: string | null = null;
    setFailed(false);
    setSrc(null);
    setOpen(false);

    if (file) {
      objectUrl = URL.createObjectURL(file);
      setSrc(objectUrl);
      return () => {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
      };
    }

    if (!attachmentId) return undefined;
    api
      .fetchAttachmentBlob(attachmentId)
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setSrc(objectUrl);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file, attachmentId]);

  useEffect(() => {
    if (!open) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open]);

  if (failed) {
    return (
      <span className={`image-preview is-failed ${size}`} title="图片加载失败">
        <Icon name="image" size={size === 'sm' ? 16 : 22} />
      </span>
    );
  }

  const lightbox =
    open && src ? (
      createPortal(
        <div
          className="image-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={`图片预览：${alt}`}
          onClick={() => setOpen(false)}
        >
          <div className="image-lightbox-inner" onClick={(event) => event.stopPropagation()}>
            <button
              type="button"
              className="image-lightbox-close"
              onClick={() => setOpen(false)}
              aria-label="关闭图片预览"
            >
              <Icon name="close" size={16} />
            </button>
            <img src={src} alt={alt} />
            <div className="image-lightbox-caption">{alt}</div>
          </div>
        </div>,
        document.body,
      )
    ) : null;

  return (
    <>
      <button
        type="button"
        className={`image-preview ${size}`}
        onClick={() => {
          if (src) setOpen(true);
        }}
        disabled={!src}
        title={src ? `点击放大预览：${alt}` : '图片加载中…'}
        aria-label={`预览图片 ${alt}`}
      >
        {src ? <img src={src} alt={alt} /> : <Spinner size={14} />}
      </button>
      {lightbox}
    </>
  );
}