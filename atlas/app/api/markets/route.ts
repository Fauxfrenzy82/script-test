import { json } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  return json({
    ok: false,
    disabled: true,
    scope: 'Polygon-only DeFi research',
    message: 'Morpho market inventory is now served by /api/morpho.',
    replacement: '/api/morpho',
  }, 410);
}
