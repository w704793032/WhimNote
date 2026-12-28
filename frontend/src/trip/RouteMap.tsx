// 可选高德 JS 地图：从 /api/amap/status 的 js_key 动态加载脚本。
// 无 key / 脚本加载失败 / 地点缺坐标时一律回退到「路线示意 + 地点列表」，不阻塞行程其他部分。
import { useEffect, useMemo, useRef, useState } from 'react';
import { TripIcon } from './TripIcons';
import { findPlaceForItem } from './trip-utils';
import type { DayPlan, Place } from './trip-types';

interface AmapMapInstance {
  clearMap: () => void;
  add: (overlay: unknown) => void;
  setFitView: () => void;
  destroy?: () => void;
}

interface AmapNamespace {
  Map: new (container: HTMLElement, options: Record<string, unknown>) => AmapMapInstance;
  Marker: new (options: Record<string, unknown>) => unknown;
  Polyline: new (options: Record<string, unknown>) => unknown;
}

declare global {
  interface Window {
    AMap?: AmapNamespace;
  }
}

let amapLoadState: { key: string; promise: Promise<void> } | null = null;

function loadAmapScript(key: string): Promise<void> {
  if (typeof window === 'undefined') return Promise.reject(new Error('当前环境不支持地图'));
  if (window.AMap) return Promise.resolve();
  if (amapLoadState && amapLoadState.key === key) return amapLoadState.promise;
  const promise = new Promise<void>((resolve, reject) => {
    const script = document.createElement('script');
    script.src = 'https://webapi.amap.com/maps?v=2.0&key=' + encodeURIComponent(key);
    script.async = true;
    script.dataset.tripAmap = '1';
    let settled = false;
    const timer = window.setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error('地图脚本加载超时'));
    }, 12000);
    script.onload = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      if (window.AMap) resolve();
      else reject(new Error('地图脚本未就绪'));
    };
    script.onerror = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      reject(new Error('地图脚本加载失败'));
    };
    document.head.appendChild(script);
  });
  amapLoadState = { key, promise };
  promise.catch(() => {
    if (amapLoadState && amapLoadState.key === key) amapLoadState = null;
  });
  return promise;
}

interface RouteMapProps {
  day: DayPlan | null | undefined;
  places: Place[];
  jsKey?: string | null;
  amapConfigured?: boolean | null;
}

type MapState = 'none' | 'loading' | 'ready' | 'error';

export function RouteMap({ day, places, jsKey, amapConfigured }: RouteMapProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<AmapMapInstance | null>(null);
  const [state, setState] = useState<MapState>(jsKey ? 'loading' : 'none');
  const [errorText, setErrorText] = useState('');

  const stops = useMemo(() => {
    return (day?.items ?? []).map((item) => {
      const place = findPlaceForItem(item, places);
      const longitude = place && typeof place.longitude === 'number' && Number.isFinite(place.longitude) ? place.longitude : null;
      const latitude = place && typeof place.latitude === 'number' && Number.isFinite(place.latitude) ? place.latitude : null;
      return {
        item,
        place,
        coordinate: longitude !== null && latitude !== null ? ([longitude, latitude] as [number, number]) : null,
      };
    });
  }, [day, places]);

  const hasCoordinates = stops.some((stop) => stop.coordinate !== null);

  useEffect(() => {
    let cancelled = false;
    if (!jsKey) {
      setState('none');
      setErrorText('');
      return;
    }
    setState('loading');
    setErrorText('');
    loadAmapScript(jsKey)
      .then(() => {
        if (cancelled) return;
        if (!containerRef.current || !window.AMap) {
          setState('error');
          setErrorText('地图初始化失败');
          return;
        }
        if (!mapRef.current) {
          try {
            mapRef.current = new window.AMap.Map(containerRef.current, {
              zoom: 12,
              viewMode: '2D',
              resizeEnable: true,
            });
          } catch {
            setState('error');
            setErrorText('地图初始化失败');
            return;
          }
        }
        setState('ready');
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        setState('error');
        setErrorText(error instanceof Error ? error.message : '地图加载失败');
      });
    return () => {
      cancelled = true;
    };
  }, [jsKey]);

  useEffect(() => {
    return () => {
      if (mapRef.current) {
        try {
          mapRef.current.destroy?.();
        } catch {
          // 忽略销毁异常
        }
        mapRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    if (!map || state !== 'ready' || !window.AMap) return;
    try {
      map.clearMap();
      const withCoords = stops.filter((stop) => stop.coordinate !== null);
      withCoords.forEach((stop, index) => {
        map.add(
          new window.AMap!.Marker({
            position: stop.coordinate,
            title: stop.item.place_name,
            label: { content: String(index + 1), direction: 'top' },
          }),
        );
      });
      const path = withCoords.map((stop) => stop.coordinate as [number, number]);
      if (path.length > 1) {
        map.add(
          new window.AMap!.Polyline({
            path,
            strokeColor: '#2f6b57',
            strokeWeight: 5,
            strokeOpacity: 0.85,
            showDir: true,
          }),
        );
      }
      if (path.length) map.setFitView();
    } catch {
      setState('error');
      setErrorText('地图渲染失败');
    }
  }, [stops, state]);

  const showMap = state === 'ready' && hasCoordinates;

  let note: string;
  if (state === 'loading') note = '正在加载地图…';
  else if (state === 'error') note = '地图不可用（' + (errorText || '加载失败') + '），已显示地点列表';
  else if (state === 'none') note = '地图未配置，已显示地点列表';
  else if (!hasCoordinates) note = '地点暂无坐标，已显示地点列表';
  else if (amapConfigured === false) note = '路线/耗时为估算';
  else note = '点击标签可切换天数查看路线';

  return (
    <div className="trip-map-wrap" aria-label="路线地图与地点">
      <div
        className="trip-map-canvas"
        ref={containerRef}
        style={{ display: showMap ? 'block' : 'none' }}
        aria-label="高德路线地图"
      />
      {!showMap && (
        <div className="trip-map-fallback">
          <div className="trip-map-fallback-head">
            <span className="trip-map-badge">
              <TripIcon name="route" size={13} />
              路线示意
            </span>
            <span className="trip-map-note">{note}</span>
          </div>
          {stops.length > 0 ? (
            <ol className="trip-map-stops">
              {stops.map((stop, index) => (
                <li className="trip-map-stop" key={stop.item.id}>
                  <span className="trip-map-stop-index">{index + 1}</span>
                  <span className="trip-map-stop-copy">
                    <strong>{stop.item.place_name}</strong>
                    <small>
                      {stop.item.start_time ? stop.item.start_time + '–' + stop.item.end_time : '时间待定'}
                      {stop.coordinate === null ? ' · 坐标待补充' : ''}
                      {stop.item.travel_minutes_from_previous > 0
                        ? ' · 上一站出发 ' + stop.item.travel_minutes_from_previous + ' 分钟'
                        : ''}
                    </small>
                  </span>
                </li>
              ))}
            </ol>
          ) : (
            <div className="trip-map-empty">当天暂未安排地点</div>
          )}
        </div>
      )}
      {showMap && (
        <div className="trip-map-foot">
          <span className="trip-map-note">{note}</span>
        </div>
      )}
    </div>
  );
}
