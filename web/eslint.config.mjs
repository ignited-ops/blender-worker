import { defineConfig, globalIgnores } from 'eslint/config';
import nextVitals from 'eslint-config-next/core-web-vitals';
import nextTs from 'eslint-config-next/typescript';
import prettier from 'eslint-config-prettier/flat';

const eslintConfig = defineConfig([
    // Next.js 官方的规则集：React、React Hooks、无障碍，以及 TypeScript
    ...nextVitals,
    ...nextTs,
    // 排版交给 Prettier（npm run format:check），这里关掉和它重叠的规则
    prettier,
    // 不检查构建产物和自动生成的文件
    globalIgnores(['.next/**', 'out/**', 'build/**', 'coverage/**', 'next-env.d.ts']),
]);

export default eslintConfig;
