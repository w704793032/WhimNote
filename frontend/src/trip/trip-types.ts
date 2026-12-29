// 行程工作台前端类型 —— 对齐 docs/v06-实施契约.md §4.2 与 §8.3 的 itinerary JSON。
// 后端可选字段较多，这里尽量宽容；渲染层用 trip-utils 做防御性归一。

export type TripStatus =
  | 'draft'
  | 'planning'
  | 'planned'
  | 'needs_places'
  | 'failed'
  | 'archived'
  | (string & {});
export type Pace = 'comfortable' | 'balanced' | 'special_forces' | (string & {});
export type PlaceType = 'hotel' | 'attraction' | 'restaurant' | 'shopping' | 'indoor' | 'other' | (string & {});
export type TravelMode = 'walking' | 'driving' | 'bicycling' | 'transit' | (string & {});
export type WeatherFit = 'good' | 'caution' | 'poor' | 'unavailable' | (string & {});

export interface TripBudget {
  currency?: string;
  total?: number | null;
  note?: string;
  [key: string]: unknown;
}

export interface TripBrief {
  destination?: string;
  departure_city?: string;
  start_date?: string;
  days?: number;
  travelers?: string[] | string | null;
  budget?: TripBudget | number | string | null;
  preferences?: string[] | string | null;
  constraints?: string[] | string | null;
  pace?: Pace;
  max_walking_km?: number;
  travel_mode?: TravelMode;
  travel_modes?: TravelMode[];
  start_time?: string;
  end_time?: string;
  day_windows?: Record<string, { start_time?: string; end_time?: string }>;
  lodging_area?: string;
  notes?: string;
  places?: unknown[];
  [key: string]: unknown;
}

export interface Trip {
  id: string;
  title?: string | null;
  destination?: string | null;
  departure_city?: string | null;
  start_date?: string | null;
  days?: number | null;
  status?: TripStatus | null;
  brief?: TripBrief | null;
  brief_json?: string | TripBrief | null;
  source_refs?: unknown[];
  current_version?: number | null;
  current_version_id?: string | null;
  applied_version?: number | null;
  created_at?: number | string | null;
  updated_at?: number | string | null;
  [key: string]: unknown;
}

export interface Place {
  name: string;
  type?: PlaceType;
  address?: string;
  longitude?: number | null;
  latitude?: number | null;
  duration_minutes?: number;
  priority?: number;
  indoor?: boolean;
  opening_hours?: string;
  locked?: boolean;
  meal_slot?: 'lunch' | 'dinner' | string | null;
  [key: string]: unknown;
}

export interface ItineraryItem {
  id: string;
  place_id: string;
  place_name: string;
  place_type: PlaceType;
  start_time: string;
  end_time: string;
  duration_minutes: number;
  travel_minutes_from_previous: number;
  distance_km_from_previous: number;
  travel_mode_from_previous?: string;
  note: string;
  locked: boolean;
  weather_fit: WeatherFit;
  [key: string]: unknown;
}

export interface DayWeather {
  label?: string;
  temperature?: string;
  rain_probability?: number;
  fit?: WeatherFit | string;
  source?: string;
  origin?: string;
  weather_status?: string;
  [key: string]: unknown;
}

export interface DayPlan {
  day: number;
  date: string;
  weather?: DayWeather | null;
  items: ItineraryItem[];
  total_travel_minutes: number;
  total_distance_km: number;
  warnings: string[];
  [key: string]: unknown;
}

export interface ItineraryOperation {
  type?: string;
  target?: string;
  day?: number | null;
  pace?: Pace | null;
  value?: unknown;
  [key: string]: unknown;
}

export interface ItineraryOptimization {
  method?: string;
  meal_windows?: Record<string, string>;
  validation_issues?: unknown;
  [key: string]: unknown;
}

export interface Itinerary {
  id?: string;
  origin?: string;
  origin_location?: Record<string, unknown> | null;
  start_date?: string;
  days?: number;
  start_time?: string;
  end_time?: string;
  pace?: Pace;
  travel_mode?: TravelMode;
  travel_modes?: TravelMode[];
  max_walking_km?: number;
  places: Place[];
  initial_places?: Place[];
  day_plans: DayPlan[];
  operations?: ItineraryOperation[];
  version?: number;
  created_at?: number | string | null;
  updated_at?: number | string | null;
  optimization?: ItineraryOptimization | null;
  [key: string]: unknown;
}

export interface TripVersion {
  version: number;
  created_at?: number | string | null;
  message?: string | null;
  reply_md?: string | null;
  [key: string]: unknown;
}

export interface TripDetail {
  trip: Trip;
  itinerary: Itinerary | null;
  versions: TripVersion[];
  thread_id?: string | null;
}

export interface TripCreatePayload {
  title?: string;
  brief?: TripBrief;
  auto_start?: boolean;
  from_message_id?: string;
}

export interface TripUpdatePayload {
  title?: string;
  brief?: TripBrief;
}

export interface TripCreateResponse {
  trip: Trip;
  thread_id?: string | null;
  job_id?: string | null;
}

export interface TripMutationResponse {
  reply?: string;
  trip?: Trip;
  itinerary?: Itinerary | null;
  version?: number | null;
  operations?: ItineraryOperation[];
  notes?: string[];
  change_sets?: ChangeSet[];
  thread_id?: string | null;
  [key: string]: unknown;
}

export interface TripRetryResponse {
  trip: Trip;
  job_id?: string | null;
}

export interface ChangeItem {
  action?: 'create' | 'update' | 'delete' | string;
  object_type?: string;
  object_id?: string | null;
  before?: Record<string, unknown> | null;
  after?: Record<string, unknown> | null;
  [key: string]: unknown;
}

export type ChangeStatus = 'pending' | 'applied' | 'rejected' | 'undone' | 'reverted' | string;

export interface ChangeSet {
  id: string;
  origin?: string;
  status?: ChangeStatus;
  title?: string;
  summary_md?: string;
  items?: ChangeItem[];
  source_refs?: unknown[];
  thread_id?: string | null;
  message_id?: string | null;
  created_at?: number | string | null;
  resolved_at?: number | string | null;
  [key: string]: unknown;
}

export interface AmapStatus {
  configured: boolean;
  js_key?: string | null;
}

export interface TripThreadMessage {
  id?: string;
  thread_id?: string;
  role?: string;
  content_md?: string;
  content?: string;
  created_at?: number | string | null;
  [key: string]: unknown;
}

/** 行程工作台聊天气泡（前端展示用）。 */
export interface TripChatMessage {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  notes?: string[];
  operations?: ItineraryOperation[];
  changeSets?: ChangeSet[];
  version?: number | null;
  pending?: boolean;
  error?: boolean;
}
