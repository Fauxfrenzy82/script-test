import type { Metadata, Viewport } from 'next';
import './globals.css';
export const metadata: Metadata = { title: 'KRATOS — Research Atlas', description: 'An evidence-first instrument for interrogating DeFi research.', applicationName: 'KRATOS Research Atlas', robots: { index: false, follow: false } };
export const viewport: Viewport = { width: 'device-width', initialScale: 1, themeColor: '#eeece5' };
export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) { return <html lang="en"><body>{children}</body></html>; }