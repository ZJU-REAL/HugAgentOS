/**
 * Saves an in-memory blob as a local file: ObjectURL → simulated `<a download>` click → release.
 * The link is attached while clicking (Firefox ignores detached links) and the URL is released a moment
 * later so the browser has started reading it (revoking synchronously can cancel the download in Safari).
 */
export function saveBlob(blob: Blob, filename: string): void {
  const blobUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = blobUrl;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
  }
}

