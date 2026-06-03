import type { Metadata } from "next";
import { Inter } from "next/font/google";
import { Sidebar } from "@/components/nav/sidebar";
import { ShellMain } from "@/components/nav/shell-main";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });

export const metadata: Metadata = {
  title: "Avansa — Dashboard",
  description: "AI front office for service businesses.",
  icons: {
    // SVG favicon is resolution-independent — renders crisp at every
    // browser-tab DPI without needing multiple raster sizes (16/32/180px).
    // The 120x120 PNG sibling under web/landing/ exists only for the Google
    // OAuth consent screen upload, which requires a fixed-size raster.
    icon: [{ url: "/avansa-icon.svg", type: "image/svg+xml" }],
  },
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className={inter.variable}>
      <body className="min-h-screen bg-white font-sans">
        <div className="flex min-h-screen">
          <Sidebar />
          <ShellMain>{children}</ShellMain>
        </div>
      </body>
    </html>
  );
}
