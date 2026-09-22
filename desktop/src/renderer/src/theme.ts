import dylenLogo from './assets/logo/ocean-light.png';

export interface ThemeDefinition {
  id: string;
  name: string;
  tagline: string;
  darkLogo: string;
  lightLogo: string;
}

export const THEMES: Record<string, ThemeDefinition> = {
  focus: {
    id: 'focus',
    name: 'Essential',
    tagline: 'Distraction-free monochrome for pure clarity.',
    darkLogo: dylenLogo,
    lightLogo: dylenLogo,
  },
  cliff: {
    id: 'cliff',
    name: 'Cliffside Serenity',
    tagline: 'Warm amber & copper tones for focused workflows.',
    darkLogo: dylenLogo,
    lightLogo: dylenLogo,
  },
  forest: {
    id: 'forest',
    name: 'Deep Forest',
    tagline: 'Restoring mental energy via organic emerald tones.',
    darkLogo: dylenLogo,
    lightLogo: dylenLogo,
  },
  ocean: {
    id: 'ocean',
    name: 'Oceanic Logic',
    tagline: 'Promoting stability and deep logic processing.',
    darkLogo: dylenLogo,
    lightLogo: dylenLogo,
  },
  library: {
    id: 'library',
    name: 'Scholastic Library',
    tagline: 'Dark Academia aesthetic for methodical investigation.',
    darkLogo: dylenLogo,
    lightLogo: dylenLogo,
  },
  aurora: {
    id: 'aurora',
    name: 'Aurora Borealis',
    tagline: 'Vibrant violet & emerald glow for nocturnal focus.',
    darkLogo: dylenLogo,
    lightLogo: dylenLogo,
  },
};

export default THEMES;
