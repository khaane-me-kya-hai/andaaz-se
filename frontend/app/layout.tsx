import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Andaaz Se | Recipes with the evidence",
  description: "Turn traditional cooking videos into evidence-backed recipes.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
