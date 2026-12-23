import { json } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  return json({
    ok: false,
    disabled: true,
    scope: 'Polygon-only DeFi research',
    message: 'Polygon liquidation economics are now served by /api/morpho.',
    replacement: '/api/morpho',
  }, 410);
}
