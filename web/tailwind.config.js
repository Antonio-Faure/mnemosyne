/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        // Warm cream surfaces. Text uses the inverted `slate` scale below.
        ink: {
          950: "#f4eddf",
          900: "#faf4e8",
          850: "#fffaf0",
          800: "#efe4d2",
          750: "#e7dac4",
          700: "#d6c7ae",
          600: "#bfae93",
        },
        // Inverted warm-neutral scale: 100 is primary text, 400 is meta.
        slate: {
          50: "#1f1c18",
          100: "#2b2620",
          200: "#3a342c",
          300: "#4d463c",
          400: "#6f6557",
          500: "#6b6153",
          600: "#a49884",
          700: "#c9bda6",
          800: "#e2d7c3",
          900: "#f0e6d5",
          950: "#faf4e8",
        },
        // Darker accent text shades for legibility on cream.
        sky: { 200: "#075985", 300: "#0369a1", 400: "#0284c7" },
        emerald: { 300: "#065f46", 400: "#047857" },
        teal: { 300: "#115e59" },
        amber: { 300: "#92400e" },
        rose: { 200: "#9f1239", 300: "#be123c", 400: "#be123c" },
        pink: { 300: "#be185d" },
        violet: { 300: "#6d28d9" },
        orange: { 300: "#9a3412" },
        red: { 300: "#b91c1c" },
      },
      fontFamily: {
        sans: [
          "ui-sans-serif",
          "system-ui",
          "-apple-system",
          "Segoe UI",
          "Roboto",
          "Helvetica Neue",
          "Arial",
          "sans-serif",
        ],
        mono: [
          "ui-monospace",
          "SFMono-Regular",
          "Menlo",
          "Consolas",
          "Liberation Mono",
          "monospace",
        ],
      },
    },
  },
  plugins: [],
};
