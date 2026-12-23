import { NextRequest, NextResponse } from 'next/server';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

const workerUrl = () => (process.env.KRATOS_WORKER_URL || 'https://beefy-ethereum-fork-test.onrender.com').replace(/\/$/, '');

export async function GET() {
  try {
    const response = await fetch(workerUrl() + '/network', { cache: 'no-store' });
    const body = await response.json();
    return NextResponse.json(body, { status: response.status });
  } catch (error) {
    return NextResponse.json({ ok: false, error: error instanceof Error ? error.message : 'Worker unavailable' }, { status: 502 });
  }
}

export async function POST(request: NextRequest) {
  try {
    const body = await request.json();
    const chain = String(body?.chain || '').toLowerCase();
    const token = String(body?.token || '');
    if (chain !== 'polygon') {
      return NextResponse.json({ ok: false, error: 'KRATOS research scope is fixed to Polygon (chain 137).' }, { status: 403 });
    }
    if (!token) return NextResponse.json({ ok: false, error: 'Worker control token required' }, { status: 401 });
    const response = await fetch(workerUrl() + '/network', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
      body: JSON.stringify({ chain }),
      cache: 'no-store',
    });
    const result = await response.json();
    return NextResponse.json(result, { status: response.status });
  } catch (error) {
    return NextResponse.json({ ok: false, error: error instanceof Error ? error.message : 'Network switch failed' }, { status: 502 });
  }
}
