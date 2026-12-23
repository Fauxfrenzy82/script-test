import { json } from '@/lib/db';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export async function GET() {
  return json({
    ok: false,
    disabled: true,
    scope: 'Polygon-only DeFi research',
    message: 'Cross-chain advanced research is outside the active KRATOS scope.',
    replacement: '/api/morpho',
  }, 410);
}
