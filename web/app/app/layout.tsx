import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { Sidebar } from "@/components/nav/sidebar";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });

export const metadata: Metadata = {
  title: "Avansa — Dashboard",
  description: "AI front office for service businesses.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className={inter.variable}>
      <body className="min-h-screen bg-slate-50 font-sans">
        <div className="flex min-h-screen">
          <Sidebar />
          <main className="flex-1 overflow-x-hidden">
            <div className="mx-auto max-w-7xl px-6 py-8 md:px-10 md:py-10">
              {children}
            </div>
          </main>
        </div>
      </body>
    </html>
  );
}
