// 逐日行程展示：总览指标、日程标签、天气、警告、可选地图、路线、时间线、候选地点。
import { useMemo, useState } from 'react';
import { RouteMap } from './RouteMap';
import { TripIcon, placeTypeIcon, travelModeIcon, weatherIcon } from './TripIcons';
import {
  collectWarnings,
  countItineraryItems,
  formatDayDate,
  formatMinutes,
  getWeatherView,
  paceLabel,
  placeTypeLabel,
  travelModeLabel,
  travelModesLabel,
  weatherFitLabel,
} from './trip-utils';
import type { Itinerary, TripBrief } from './trip-types';

interface TripItineraryViewProps {
  itinerary: Itinerary;
  brief: TripBrief;
  amap: { configured: boolean | null; jsKey: string | null };
  activeDay: number;
  onActiveDay: (day: number) => void;
}

function fitTone(fit: string): 'ok' | 'warn' | 'danger' | 'muted' {
  if (fit === 'good') return 'ok';
  if (fit === 'caution') return 'warn';
  if (fit === 'poor') return 'danger';
  return 'muted';
}

export function TripItineraryView({ itinerary, brief, amap, activeDay, onActiveDay }: TripItineraryViewProps) {
  const [placesOpen, setPlacesOpen] = useState(true);
  const dayPlans = itinerary.day_plans;
  const activePlan = dayPlans.find((plan) => plan.day === activeDay) ?? dayPlans[0] ?? null;
  const totals = useMemo(() => countItineraryItems(itinerary), [itinerary]);
  const warnings = useMemo(() => collectWarnings(activePlan, itinerary), [activePlan, itinerary]);
  const weather = getWeatherView(activePlan?.weather);
  const mode = itinerary.travel_mode || brief.travel_mode || 'walking';
  const modeList = (Array.isArray(itinerary.travel_modes) ? itinerary.travel_modes : []).map((m) => String(m)).filter(Boolean);
  const travelModes = modeList.length > 0 ? modeList : ((Array.isArray(brief.travel_modes) && brief.travel_modes.length > 0) ? brief.travel_modes.map((m) => String(m)) : [mode]);
  const pace = itinerary.pace || brief.pace || 'balanced';
  const modeIcon = travelModes.length > 1 ? 'route' : travelModeIcon(mode);
  const items = activePlan?.items ?? [];
  const candidatePlaces = itinerary.places.length > 0 ? itinerary.places : itinerary.initial_places ?? [];
  const originText = itinerary.origin || brief.destination || '起点';

  const legs = items.map((item, index) => ({
    key: item.id + '-' + index,
    from: index === 0 ? originText : items[index - 1].place_name,
    to: item.place_name,
    minutes: item.travel_minutes_from_previous,
    km: item.distance_km_from_previous,
    mode: item.travel_mode_from_previous || '',
  }));

  const weatherSource =
    weather.source && /demo forecast/i.test(weather.source) ? '示例数据（非实时）' : weather.source;

  return (
    <section className="trip-itinerary" aria-label="逐日行程">
      <div className="trip-itinerary-top">
        <div>
          <span className="trip-eyebrow">ITINERARY</span>
          <h2 className="trip-section-title">
            {itinerary.origin || brief.destination || '目的地'} · 逐日安排
            {typeof itinerary.version === 'number' && itinerary.version > 0 && (
              <span className="trip-chip">v{itinerary.version}</span>
            )}
          </h2>
        </div>
        <div className="trip-metrics" aria-label="行程总览">
          <span>
            <strong>{totals.places}</strong> 项安排
          </span>
          <span>
            <strong>{Math.round(totals.travelMinutes)}</strong> 分钟交通
          </span>
          <span>
            <strong>{totals.distanceKm.toFixed(1)}</strong> 公里
          </span>
        </div>
      </div>

      <div className="trip-config-chips">
        <span className="trip-chip">
          <TripIcon name="flag" size={12} />
          {paceLabel(pace)}节奏
        </span>
        <span className="trip-chip">
          <TripIcon name={modeIcon} size={12} />
          {travelModesLabel(travelModes, mode)}
        </span>
        <span className="trip-chip">
          <TripIcon name="walk" size={12} />
          每日步行 ≤ {Number(itinerary.max_walking_km ?? brief.max_walking_km ?? 0)} km
        </span>
        {(itinerary.start_time || brief.start_time) && (
          <span className="trip-chip">
            <TripIcon name="clock" size={12} />
            {itinerary.start_time || brief.start_time}–{itinerary.end_time || brief.end_time || '21:00'}
          </span>
        )}
        {amap.configured === false && (
          <span className="trip-chip trip-chip-warn">
            <TripIcon name="info" size={12} />
            路线/耗时为估算
          </span>
        )}
      </div>

      {dayPlans.length === 0 ? (
        <div className="trip-inline-empty">
          <TripIcon name="calendar" size={20} />
          <div>
            <strong>这个版本还没有逐日安排</strong>
            <p>day_plans 为空：可能是候选项被时间窗/营业时间过滤，或规划尚未完成。可以重试规划，或在对话里让助理调整时间窗与地点。</p>
          </div>
        </div>
      ) : (
        <>
          <div className="trip-day-tabs" role="tablist" aria-label="选择查看的天数">
            {dayPlans.map((plan) => (
              <button
                type="button"
                role="tab"
                key={plan.day}
                aria-selected={activePlan?.day === plan.day}
                className={activePlan?.day === plan.day ? 'trip-day-tab is-active' : 'trip-day-tab'}
                onClick={() => onActiveDay(plan.day)}
              >
                <span>第 {plan.day} 天</span>
                <small>{formatDayDate(plan.date) || plan.date}</small>
                {plan.items.length === 0 && <em>空</em>}
              </button>
            ))}
          </div>

          {activePlan && (
            <div className="trip-day-panel" role="tabpanel" aria-label={'第 ' + activePlan.day + ' 天安排'}>
              <div className="trip-day-overview">
                <div className={'trip-weather' + (weather.unavailable ? ' is-unavailable' : '')}>
                  <span className="trip-weather-icon">
                    <TripIcon name={weatherIcon(weather.fit)} size={20} />
                  </span>
                  <div className="trip-weather-copy">
                    <strong>{weather.label}</strong>
                    <span>
                      {weather.temperature ? weather.temperature : weather.unavailable ? '出发前请再查天气' : '温度待确认'}
                      {weather.rain !== null ? ' · 降雨概率 ' + weather.rain + '%' : ''}
                    </span>
                  </div>
                  <div className="trip-weather-side">
                    {weatherSource && <small>{weatherSource}</small>}
                    <span className={'trip-pill trip-pill-' + fitTone(weather.fit)}>{weatherFitLabel(weather.fit)}</span>
                  </div>
                </div>
                <div className="trip-day-totals">
                  <span>
                    <strong>{items.length}</strong> 个地点
                  </span>
                  <span>
                    <strong>{Math.round(activePlan.total_travel_minutes || 0)}</strong> 分钟交通
                  </span>
                  <span>
                    <strong>{Number(activePlan.total_distance_km || 0).toFixed(1)}</strong> 公里
                  </span>
                </div>
              </div>

              {warnings.length > 0 && (
                <ul className="trip-warnings" aria-label="当天警告">
                  {warnings.map((warning, index) => (
                    <li key={index}>
                      <TripIcon name="alert" size={14} />
                      <span>{warning}</span>
                    </li>
                  ))}
                </ul>
              )}

              <RouteMap
                day={activePlan}
                places={candidatePlaces}
                jsKey={amap.jsKey}
                amapConfigured={amap.configured}
              />

              {items.length > 0 ? (
                <>
                  <div className="trip-legs" aria-label="路线概览">
                    <div className="trip-subhead">
                      <span className="trip-subhead-title">
                        <TripIcon name="route" size={14} />
                        路线
                        <span className="trip-subhead-sub">{travelModeLabel(mode)}</span>
                      </span>
                      <span className="trip-hint">
                        {amap.configured === false
                          ? '高德未配置，耗时/距离为估算'
                          : '耗时与距离来自规划器（高德可用时为实际路线）'}
                      </span>
                    </div>
                    <ul className="trip-leg-list">
                      {legs.map((leg) => (
                        <li className="trip-leg" key={leg.key}>
                          <span className="trip-leg-stop">{leg.from}</span>
                          <TripIcon name="chevron-right" size={13} />
                          <span className="trip-leg-stop trip-leg-stop-to">{leg.to}</span>
                          <span className="trip-leg-meta">
                            <TripIcon name={leg.mode ? travelModeIcon(leg.mode) : modeIcon} size={12} />
                            {leg.mode ? travelModeLabel(leg.mode) + ' · ' : ''}
                            {leg.minutes > 0 || leg.km > 0
                              ? formatMinutes(leg.minutes) + ' · ' + Number(leg.km || 0).toFixed(1) + ' 公里'
                              : '开始游览'}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>

                  <ol className="trip-timeline" aria-label={'第 ' + activePlan.day + ' 天时间线'}>
                    {items.map((item, index) => (
                      <li className="trip-tl-item" key={item.id + '-' + index}>
                        <div className="trip-tl-time">
                          <strong>{item.start_time || '—'}</strong>
                          <span>{item.end_time || '—'}</span>
                        </div>
                        <div className="trip-tl-track" aria-hidden="true">
                          <span className={'trip-tl-dot fit-' + item.weather_fit}>{index + 1}</span>
                          {index < items.length - 1 && <span className="trip-tl-line" />}
                        </div>
                        <article className="trip-tl-card">
                          <div className="trip-tl-main">
                            <div className="trip-tl-tags">
                              <span className={'trip-type-tag trip-type-' + item.place_type}>
                                <TripIcon name={placeTypeIcon(item.place_type)} size={12} />
                                {placeTypeLabel(item.place_type)}
                              </span>
                              {item.locked && (
                                <span className="trip-lock-tag">
                                  <TripIcon name="lock" size={11} />
                                  已锁定
                                </span>
                              )}
                              {item.weather_fit === 'caution' && (
                                <span className="trip-fit-tag trip-fit-caution">天气需留意</span>
                              )}
                              {item.weather_fit === 'poor' && (
                                <span className="trip-fit-tag trip-fit-poor">天气不宜 · 建议备选</span>
                              )}
                            </div>
                            <h4 className="trip-tl-name">{item.place_name}</h4>
                            {item.note && <p className="trip-tl-note">{item.note}</p>}
                          </div>
                          <div className="trip-tl-meta">
                            {(item.travel_minutes_from_previous > 0 || item.distance_km_from_previous > 0) && (
                              <span title="抵达该地点前的交通耗时/距离">
                                <TripIcon name={modeIcon} size={12} />
                                {index === 0 ? '出发路程' : '上一站'} {formatMinutes(item.travel_minutes_from_previous)} ·{' '}
                                {Number(item.distance_km_from_previous || 0).toFixed(1)} 公里
                              </span>
                            )}
                            <span>
                              <TripIcon name="clock" size={12} />
                              停留 {formatMinutes(item.duration_minutes)}
                            </span>
                          </div>
                        </article>
                      </li>
                    ))}
                  </ol>
                </>
              ) : (
                <div className="trip-inline-empty">
                  <TripIcon name="map-pin" size={18} />
                  <div>
                    <strong>这一天还没有排入地点</strong>
                    <p>可以切换到其他天，或在对话里让助理减少时间窗约束、补充候选地点后重新规划。</p>
                  </div>
                </div>
              )}
            </div>
          )}
        </>
      )}

      <section className="trip-places" aria-label="候选地点">
        <button
          type="button"
          className="trip-places-toggle"
          onClick={() => setPlacesOpen((value) => !value)}
          aria-expanded={placesOpen}
        >
          <span className="trip-subhead-title">
            <TripIcon name="map-pin" size={14} />
            候选地点
            <span className="trip-count">{candidatePlaces.length}</span>
            <span className="trip-subhead-sub">已选入行程与未排入的地点都在这里</span>
          </span>
          <TripIcon name="chevron-down" size={15} className={placesOpen ? 'trip-chevron is-open' : 'trip-chevron'} />
        </button>
        {placesOpen &&
          (candidatePlaces.length === 0 ? (
            <p className="trip-places-empty">这个版本没有候选地点记录（未使用候选地点或候选被清空）。</p>
          ) : (
            <ul className="trip-place-list">
              {candidatePlaces.map((place, index) => (
                <li className="trip-place" key={place.name + '-' + index}>
                  <span className={'trip-place-icon trip-type-' + (place.type || 'other')}>
                    <TripIcon name={placeTypeIcon(place.type)} size={15} />
                  </span>
                  <div className="trip-place-copy">
                    <div className="trip-place-title-row">
                      <strong>{place.name}</strong>
                      <span className="trip-place-type">{placeTypeLabel(place.type)}</span>
                      {place.locked && (
                        <span className="trip-lock-tag">
                          <TripIcon name="lock" size={10} />
                          已锁定
                        </span>
                      )}
                    </div>
                    {place.address && <span className="trip-place-address">{place.address}</span>}
                    <span className="trip-place-meta">
                      建议停留 {formatMinutes(Number(place.duration_minutes) || 90)}
                      {place.indoor ? ' · 室内' : ' · 室外'}
                      {place.opening_hours ? ' · 开放 ' + place.opening_hours : ''}
                      {place.meal_slot === 'lunch' ? ' · 午餐' : place.meal_slot === 'dinner' ? ' · 晚餐' : ''}
                      {place.longitude !== null && place.longitude !== undefined && place.latitude !== null && place.latitude !== undefined
                        ? ' · 已定位'
                        : ' · 坐标待补充'}
                    </span>
                  </div>
                </li>
              ))}
            </ul>
          ))}
      </section>
    </section>
  );
}
