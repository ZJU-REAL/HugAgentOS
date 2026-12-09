import { useRef, useState } from 'react';
import { Button, Slider } from 'antd';
import { Pause, Play, Volume2, VolumeX } from 'lucide-react';
import { t } from '../../i18n';
import { usePublicMediaUrl } from '../../hooks/usePublicMediaUrl';
import { formatClock } from '../../utils/elapsed';
import { IconButton } from '../ui';
import { ViewerLoading, ViewerMessage } from './viewer';
import './MediaPlayer.css';

interface MediaPlayerProps {
  kind: 'video' | 'audio';
  src: string;
  name: string;
}

/**
 * Native audio/video player shared by the canvas sidebar and the file preview
 * pane. Authenticated surfaces stream through HTTP Range requests; public chat
 * buffers the file into a blob first (see usePublicMediaUrl).
 */
export function MediaPlayer({ kind, src, name }: MediaPlayerProps) {
  const media = usePublicMediaUrl(src);
  const [failedUrl, setFailedUrl] = useState('');

  if (media.error) return <ViewerMessage text={media.error} reload />;
  if (media.url && failedUrl === media.url) return <ViewerMessage text={kind === 'audio' ? t('不支持播放此音频格式') : t('不支持播放此视频格式')} />;
  if (!media.url) return <ViewerLoading />;

  const onError = () => setFailedUrl(media.url);
  return <div className={`jx-mediaPlayer is-${kind}`}>
    {kind === 'video'
      ? <video src={media.url} aria-label={name} controls playsInline preload="metadata" onError={onError} />
      : <AudioPlayer src={media.url} name={name} onError={onError} />}
  </div>;
}

const SPEEDS = [1, 1.25, 1.5, 2, 0.75];

function AudioPlayer({ src, name, onError }: { src: string; name: string; onError: () => void }) {
  const ref = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [speed, setSpeed] = useState(1);
  const [muted, setMuted] = useState(false);
  const toggle = () => {
    const audio = ref.current;
    if (!audio) return;
    if (audio.paused) void audio.play().catch(onError); else audio.pause();
  };
  return <>
    <h2 title={name}>{name.replace(/\.[^.]+$/, '')}</h2>
    <div className="jx-audio">
      <audio ref={ref} src={src} aria-label={name} muted={muted} preload="metadata" onError={onError}
        onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
        onTimeUpdate={event => setTime(event.currentTarget.currentTime)}
        onLoadedMetadata={event => setDuration(event.currentTarget.duration)} />
      <IconButton label={playing ? t('暂停') : t('播放')} icon={playing ? <Pause /> : <Play />} className="jx-audio-play" onClick={toggle} />
      <span>{formatClock(Math.floor(time))}</span>
      <Slider min={0} max={duration || 1} step={0.1} value={time} tooltip={{ open: false }} ariaLabelForHandle={t('播放位置')}
        onChange={value => { if (ref.current) ref.current.currentTime = value; setTime(value); }} />
      <span className="is-total">{Number.isFinite(duration) ? formatClock(Math.floor(duration)) : ''}</span>
      <Button type="text" size="small" aria-label={t('播放速度')} onClick={() => {
        const next = SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length];
        setSpeed(next);
        if (ref.current) ref.current.playbackRate = next;
      }}>{speed}x</Button>
      <IconButton label={muted ? t('取消静音') : t('静音')} icon={muted ? <VolumeX /> : <Volume2 />} onClick={() => setMuted(value => !value)} />
    </div>
  </>;
}
