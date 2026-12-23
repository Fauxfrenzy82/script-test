import { json } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  return json({
    ok: false,
    disabled: true,
    scope: 'Polygon-only DeFi research',
    message: 'Liquidation plans and candidates are now served by /api/morpho.',
    replacement: '/api/morpho',
  }, 410);
}
