export type DietType = "veg" | "jain" | "eggetarian" | "nonveg";

export type AllergenCode =
  | "dairy"
  | "egg"
  | "gluten"
  | "peanut"
  | "shellfish"
  | "soy"
  | "tree_nut";

export type CityName =
  | "Bengaluru"
  | "Mumbai"
  | "Delhi"
  | "Hyderabad"
  | "Pune"
  | "Chennai";

export type OrderStatus =
  | "PLACED"
  | "ACCEPTED"
  | "PREPARING"
  | "OUT_FOR_DELIVERY"
  | "DELIVERED"
  | "CANCELLED";

export interface ApiErrorEnvelope {
  error: {
    code: string;
    message: string;
    details?: unknown;
  };
}

export interface UserResponse {
  id: string;
  email: string | null;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_at: string;
  user: UserResponse;
}

export interface EvalTokenResponse {
  token: string;
}

export interface ProfilePayload {
  diet: DietType;
  allergens: AllergenCode[];
  city: CityName;
  budget: number | null;
}

export interface AddressResponse {
  id: string;
  city: CityName;
  lat: number;
  lng: number;
  is_default: boolean;
}

export interface AddressCreatePayload {
  city: CityName;
  lat: number;
  lng: number;
  is_default: boolean;
}

export interface CartItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price_paise: number;
  line_total_paise: number;
  veg_type: string;
  spice_level: number;
}

export interface CartWarning {
  reason: string;
  detail: string;
  dish_id: string | null;
}

export interface CartResponse {
  cart_id: string | null;
  version: number;
  restaurant_id: string | null;
  restaurant_name: string | null;
  items: CartItem[];
  total_paise: number;
  eta_min: number | null;
  needs_high_value_ack: boolean;
  warnings: CartWarning[];
}

export interface OrderHistoryItem {
  from_status: string | null;
  to_status: string;
  at: string;
  actor: string;
}

export interface OrderItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price_paise: number;
  line_total_paise: number;
}

export interface OrderResponse {
  order_id: string;
  status: OrderStatus | string;
  history: OrderHistoryItem[];
  items: OrderItem[];
  total_paise: number;
  eta_min: number;
}

export interface ToolTraceEntry {
  tool: string;
  arguments: Record<string, unknown>;
  result_summary: string;
  latency_ms: number;
  is_error: boolean;
}

export interface GenieChatOrderRef {
  id: string;
  status: OrderStatus | string;
}

export interface GenieChatRequest {
  message: string;
  conversation_id: string | null;
}

export interface GenieChatResponse {
  conversation_id: string;
  reply: string;
  trace: ToolTraceEntry[];
  pending_confirmation: boolean;
  pending_total_paise: number | null;
  order: GenieChatOrderRef | null;
}
