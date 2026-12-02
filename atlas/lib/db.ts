import postgres from 'postgres';
declare global { var kratosSql: ReturnType<typeof postgres> | undefined; }
export function db() {
  if (!process.env.DATABASE_URL) throw new Error('DATABASE_URL is not configured');
  if (!global.kratosSql) global.kratosSql = postgres(process.env.DATABASE_URL, { max: 3, idle_timeout: 20, connect_timeout: 8, prepare: false, ssl: 'require', application_name: 'kratos-atlas-readonly' });
  return global.kratosSql;
}
export function json(data: unknown, status = 200) {
  return Response.json(data, { status, headers: { 'Cache-Control': 'no-store, max-age=0', 'X-Content-Type-Options': 'nosniff' } });
}
export function errorResponse(error: unknown) {
  const message = error instanceof Error ? error.message : 'Unknown server error';
  console.error('[kratos-api]', message);
  return json({ ok: false, error: 'Research data temporarily unavailable' }, 503);
}