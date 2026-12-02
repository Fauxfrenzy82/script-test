import { NextRequest, NextResponse } from 'next/server';
export function middleware(request: NextRequest) {
  const user = process.env.ATLAS_AUTH_USER;
  const password = process.env.ATLAS_AUTH_PASSWORD;
  if (!user || !password) return new NextResponse('Atlas access is not configured.', { status: 503 });
  const header = request.headers.get('authorization');
  if (header?.startsWith('Basic ')) {
    try {
      const decoded = atob(header.slice(6));
      const split = decoded.indexOf(':');
      if (split >= 0 && decoded.slice(0, split) === user && decoded.slice(split + 1) === password) {
        return NextResponse.next();
      }
    } catch {}
  }
  return new NextResponse('Authentication required.', {
    status: 401,
    headers: { 'WWW-Authenticate': 'Basic realm="KRATOS Research Atlas", charset="UTF-8"', 'Cache-Control': 'no-store' }
  });
}
export const config = { matcher: ['/((?!_next/static|_next/image|favicon.ico).*)'] };