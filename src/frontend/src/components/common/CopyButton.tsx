import { useEffect, useRef, useState } from 'react';
import { Button, message, type ButtonProps } from 'antd';
import { CheckOutlined, CopyOutlined } from '@ant-design/icons';
import { motion } from 'motion/react';
import { t } from '../../i18n';
import { copyToClipboard } from '../../utils/clipboard';

interface CopyButtonProps extends Omit<ButtonProps, 'icon' | 'onClick'> {
  /** Text to copy; if a function is passed, it is evaluated on click */
  text: string | (() => string);
}

/** Copy button: on success the icon morphs to a green ✓ for 2s (key remount + backOut pop-in), then reverts */
export function CopyButton({ text, children, ...buttonProps }: CopyButtonProps) {
  const [copied, setCopied] = useState(false);
  // No morph animation before a real copy action, or all icons pop together when a list renders
  const [hasCopied, setHasCopied] = useState(false);
  const copyRequest = useRef<AbortController | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    copyRequest.current?.abort();
    if (timerRef.current) clearTimeout(timerRef.current);
  }, []);

  const handleClick = async () => {
    copyRequest.current?.abort();
    const controller = new AbortController();
    copyRequest.current = controller;
    const ok = await copyToClipboard(typeof text === 'function' ? text() : text, controller.signal);
    if (controller.signal.aborted) return;
    if (!ok) { message.error(t('复制失败，请手动复制')); return; }
    message.success(t('已复制'));
    setHasCopied(true);
    setCopied(true);
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => setCopied(false), 2000);
  };

  return (
    <Button
      {...buttonProps}
      onClick={handleClick}
      icon={(
        <motion.span
          key={copied ? 'check' : 'copy'}
          initial={hasCopied ? { scale: 0.5, opacity: 0 } : false}
          animate={{ scale: 1, opacity: 1 }}
          transition={{ duration: 0.15, ease: 'backOut' }}
          style={{ display: 'inline-flex' }}
        >
          {copied ? <CheckOutlined style={{ color: 'var(--color-success)' }} /> : <CopyOutlined />}
        </motion.span>
      )}
    >
      {children}
    </Button>
  );
}
