export type DietType = 'veg' | 'jain' | 'egg' | 'nonveg';
export type DietInput = DietType | 'eggetarian';

export type OrderStatus =
  | 'PLACED'
  | 'ACCEPTED'
  | 'PREPARING'
  | 'OUT_FOR_DELIVERY'
  | 'DELIVERED'
  | 'CANCELLED';

export interface ApiErrorPayload {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
  };
}

export interface AddressView {
  id: string;
  label: string;
  address_line: string;
  city: string;
  lat: number;
  lng: number;
  is_default: boolean;
  created_at: string;
}

export interface AddressCreateRequest {
  label: string;
  address_line: string;
  city: string;
  lat?: number | null;
  lng?: number | null;
  is_default?: boolean;
}

export interface AddressUpdateRequest {
  label?: string;
  address_line?: string;
  city?: string;
  lat?: number | null;
  lng?: number | null;
  is_default?: boolean;
}

export interface UserProfileView {
  id: string;
  email: string;
  full_name: string;
  diet: DietType;
  allergens: string[];
  city: string;
  budget: number | null;
  is_eval_user: boolean;
  default_address: AddressView | null;
  created_at: string;
  updated_at: string;
}

export interface ProfileUpdateRequest {
  full_name?: string;
  diet?: DietInput;
  allergens?: string[];
  city?: string;
  budget?: number | null;
}

export interface RegisterRequest {
  email: string;
  password: string;
  full_name: string;
  diet: DietInput;
  allergens: string[];
  city: string;
  budget?: number | null;
  address_line?: string | null;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: 'bearer';
  expires_in: number;
  user: UserProfileView;
}

export interface VendorDescription {
  text: string;
  trust_level: 'untrusted_vendor_data';
  warning: string;
}

export interface DishSummary {
  id: string;
  restaurant_id: string;
  restaurant_name?: string | null;
  name: string;
  veg_type: 'veg' | 'egg' | 'nonveg';
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  price: number;
  prep_minutes: number;
  rating: number;
}

export interface DishView extends DishSummary {
  is_safe_for_user: boolean;
  blocked_reasons: string[];
}

export interface RestaurantSummary {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: number;
  price_band: number;
  open_hours: string;
  is_open: boolean;
  can_order_now: boolean;
  closed_reason?: string | null;
  estimated_travel_minutes?: number | null;
  matching_safe_dish_count?: number | null;
  top_safe_dishes: DishSummary[];
  vendor_description: VendorDescription;
}

export interface SearchRestaurantsResponse {
  applied_filters: Record<string, unknown>;
  restaurants: RestaurantSummary[];
  total_matches: number;
  limit: number;
  offset: number;
  fallback_notice?: string | null;
}

export interface GetMenuResponse {
  restaurant: RestaurantSummary;
  user_safety_profile: {
    diet: string;
    allergens: string[];
    budget?: number | null;
  };
  dishes: DishView[];
  total_dishes: number;
  limit: number;
  offset: number;
  safe_count: number;
  blocked_count: number;
}

export interface CartItemView {
  id?: string | null;
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  veg_type: 'veg' | 'egg' | 'nonveg';
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  prep_minutes: number;
  is_safe_for_user: boolean;
  blocked_reasons: string[];
}

export interface CartView {
  is_empty: boolean;
  version: number;
  restaurant?: RestaurantSummary | null;
  items: CartItemView[];
  subtotal: number;
  delivery_fee: number;
  simulated_charge: number;
  simulated_charge_label: string;
  total_amount: number;
  estimated_eta_minutes?: number | null;
  budget?: number | null;
  exceeds_budget: boolean;
  requires_high_value_ack: boolean;
  high_value_reasons: string[];
  warnings: string[];
}

export interface AddToCartResult {
  status: 'added' | 'rejected';
  cart?: CartView | null;
  code?: string | null;
  message?: string | null;
  blocked_reasons: string[];
  safe_alternatives: DishSummary[];
  warnings: string[];
}

export interface OrderItemSnapshot {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
}

export interface OrderStatusPushEvent {
  event_id: string;
  order_id: string;
  order_number: string;
  status: string;
  note?: string | null;
  created_at: string;
  is_terminal: boolean;
}

export interface OrderEventView {
  status: OrderStatus;
  note?: string | null;
  created_at: string;
}

export interface OrderListItem {
  order_id: string;
  order_number: string;
  status: OrderStatus;
  restaurant_id: string;
  restaurant_name: string;
  total_amount: number;
  item_count: number;
  eta_minutes: number;
  can_cancel: boolean;
  placed_at: string;
}

export interface OrderListResponse {
  orders: OrderListItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface OrderTrackingResponse {
  order_id: string;
  order_number: string;
  status: OrderStatus;
  can_cancel: boolean;
  restaurant_id: string;
  restaurant_name: string;
  total_amount: number;
  subtotal: number;
  delivery_fee: number;
  simulated_charge: number;
  simulated_charge_label: string;
  eta_minutes: number;
  remaining_minutes: number;
  placed_at: string;
  estimated_delivery_at: string;
  delivered_at?: string | null;
  cancelled_at?: string | null;
  cancel_reason?: string | null;
  items: OrderItemSnapshot[];
  events: OrderEventView[];
}

export interface CancelOrderResponse {
  order_id: string;
  order_number: string;
  status: 'CANCELLED';
  cancelled_at: string;
  refund_status: 'INITIATED_SIMULATED';
  reason?: string | null;
}

export interface ToolTraceItem {
  tool_name: string;
  arguments: Record<string, unknown>;
  status: 'ok' | 'error' | 'blocked';
  summary: Record<string, unknown>;
  latency_ms: number;
}

/** Safe client-facing preview summary — NEVER contains a confirmation ID. */
export interface PendingCheckoutView {
  stage: 'awaiting_normal_confirmation' | 'awaiting_high_value_ack';
  total_amount: number;
  requires_high_value_ack: boolean;
  normal_confirmed: boolean;
  high_value_acknowledged: boolean;
  expires_at: string;
  preview_summary: {
    restaurant?: RestaurantSummary;
    delivery_address?: AddressView;
    items?: OrderItemSnapshot[];
    subtotal?: number;
    delivery_fee?: number;
    simulated_charge?: number;
    simulated_charge_label?: string;
    total_amount?: number;
    eta_minutes?: number;
    exceeds_budget?: boolean;
    requires_high_value_ack?: boolean;
    high_value_reasons?: string[];
    warnings?: string[];
    next_step?: string;
  };
}

export interface ChatMetrics {
  model: string;
  latency_ms: number;
  tool_call_count: number;
  error_category?: string | null;
}

export interface ChatResponse {
  conversation_id: string;
  message_id: string;
  reply: string;
  tool_traces: ToolTraceItem[];
  pending_checkout?: PendingCheckoutView | null;
  order_placed?: Record<string, unknown> | null;
  needs_clarification: boolean;
  metrics: ChatMetrics;
}

export interface MessageView {
  id: string;
  role: 'user' | 'assistant' | 'tool';
  content: string;
  tool_calls_json?: Array<Record<string, unknown>> | null;
  tool_name?: string | null;
  tool_result_json?: Record<string, unknown> | null;
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  title: string;
  message_count: number;
  has_pending_checkout: boolean;
  created_at: string;
  updated_at: string;
}

export interface ConversationListResponse {
  conversations: ConversationSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface ConversationDetailResponse {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  pending_checkout?: PendingCheckoutView | null;
  messages: MessageView[];
}

export type SseEvent =
  | { event: 'message_start'; data: { conversation_id: string; user_message_id: string } }
  | { event: 'tool_call'; data: { tool_name: string; arguments: Record<string, unknown> } }
  | {
      event: 'tool_result';
      data: {
        tool_name: string;
        status: 'ok' | 'error' | 'blocked';
        summary: Record<string, unknown>;
        latency_ms?: number;
      };
    }
  | { event: 'checkout_preview'; data: PendingCheckoutView }
  | { event: 'text_delta'; data: { delta: string } }
  | { event: 'clarification'; data: { question: string } }
  | { event: 'message_complete'; data: ChatResponse }
  | { event: 'error'; data: { code: string; message: string } };
