import { json } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  return json({
    ok: false,
    disabled: true,
    scope: 'Polygon-only DeFi research',
    message: 'The global capital universe is outside the active Polygon DeFi scope.',
    replacement: '/api/morpho',
  }, 410);
}
