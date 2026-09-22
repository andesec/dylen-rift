/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./src/renderer/index.html",
    "./src/renderer/src/**/*.{js,ts,jsx,tsx}",
  ],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        background: 'rgba(var(--bg-primary), <alpha-value>)',
        surface: 'rgba(var(--bg-secondary), <alpha-value>)',
        'surface-hover': 'rgba(var(--bg-tertiary), <alpha-value>)',
        border: 'rgba(var(--border-default), <alpha-value>)',
        accent: 'rgba(var(--text-accent), <alpha-value>)',
        'accent-hover': 'rgba(var(--btn-primary-hover-bg), <alpha-value>)',
        primary: 'rgba(var(--btn-primary-bg), <alpha-value>)',
        success: 'rgba(var(--color-success), <alpha-value>)',
        warning: 'rgba(var(--color-warning), <alpha-value>)',
        danger: 'rgba(var(--color-danger), <alpha-value>)',
      },
    },
  },
  plugins: [],
}
