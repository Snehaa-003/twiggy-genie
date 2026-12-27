export const DATASET_CITIES = [
  'Bengaluru',
  'Chennai',
  'Delhi',
  'Hyderabad',
  'Mumbai',
  'Pune',
] as const;

export const CUISINES = [
  'Biryani',
  'Chinese',
  'Desserts',
  'Healthy',
  'North Indian',
  'Seafood',
  'South Indian',
  'Street Food',
] as const;

export const ALLERGEN_OPTIONS = [
  'dairy',
  'egg',
  'gluten',
  'peanut',
  'shellfish',
  'soy',
  'tree_nut',
] as const;

export const DIET_OPTIONS = [
  { value: 'veg', label: 'Vegetarian' },
  { value: 'jain', label: 'Jain' },
  { value: 'egg', label: 'Eggetarian' },
  { value: 'nonveg', label: 'Non-vegetarian' },
] as const;

export function formatINR(amount: number | null | undefined): string {
  if (amount == null || Number.isNaN(amount)) return '—';
  return `₹${Math.round(amount).toLocaleString('en-IN')}`;
}

export function formatPriceBand(band: number): string {
  return '₹'.repeat(Math.max(1, Math.min(4, band)));
}

export function formatAllergen(tag: string): string {
  return tag.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

export function formatBlockedReason(reason: string): string {
  if (reason.startsWith('allergen_conflict:')) {
    return `Contains ${formatAllergen(reason.split(':')[1] || '')}`;
  }
  if (reason === 'diet_violation:not_jain_friendly') return 'Not Jain-friendly';
  if (reason.startsWith('diet_violation:veg_only_excludes_')) return 'Not vegetarian';
  if (reason.startsWith('diet_violation:jain_excludes_')) return 'Not allowed on Jain diet';
  if (reason.startsWith('diet_violation:eggetarian_excludes_')) return 'Not eggetarian';
  return reason.replace(/[_:]/g, ' ');
}

export function formatDateTime(iso: string): string {
  try {
    return new Date(iso).toLocaleString('en-IN', {
      day: 'numeric',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

export function formatRelativeExpiry(iso: string): string {
  const diffMs = new Date(iso).getTime() - Date.now();
  if (Number.isNaN(diffMs)) return 'soon';
  if (diffMs <= 0) return 'Expired';
  const totalSec = Math.floor(diffMs / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${mins}m ${secs.toString().padStart(2, '0')}s`;
}

export function dietLabel(diet: string): string {
  switch (diet.trim().toLowerCase()) {
    case 'veg':
    case 'vegetarian':
      return 'Vegetarian';
    case 'jain':
      return 'Jain';
    case 'egg':
    case 'eggetarian':
      return 'Eggetarian';
    case 'nonveg':
    case 'non-veg':
    case 'non_veg':
      return 'Non-vegetarian';
    default:
      return diet;
  }
}

export function friendlyToolLabel(toolName: string, running = false): string {
  const labels: Record<string, [string, string]> = {
    search_restaurants: ['Searching restaurants', 'Searched restaurants'],
    get_menu: ['Fetching menu', 'Fetched menu'],
    add_to_cart: ['Adding item to cart', 'Added item check'],
    update_cart_item: ['Updating item quantity', 'Updated item quantity'],
    remove_from_cart: ['Removing item from cart', 'Removed item from cart'],
    clear_cart: ['Clearing cart', 'Cleared cart'],
    view_cart: ['Checking cart', 'Checked cart'],
    preview_order: ['Preparing order preview', 'Prepared order preview'],
    place_order: ['Placing order', 'Placed order'],
    track_order: ['Checking order status', 'Checked order status'],
    cancel_order: ['Cancelling order', 'Cancelled order'],
    get_weather: ['Checking weather', 'Checked weather'],
  };
  const pair = labels[toolName];
  if (!pair) return toolName.replace(/_/g, ' ');
  return running ? pair[0] : pair[1];
}

export function friendlyToolStatus(status: 'ok' | 'error' | 'blocked'): string {
  if (status === 'ok') return 'Completed';
  if (status === 'blocked') return 'Blocked';
  return 'Failed';
}
