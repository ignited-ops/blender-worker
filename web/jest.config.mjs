import nextJest from 'next/jest.js';

// next/jest 按 Next.js 的方式编译测试里用到的代码，并把样式文件换成替身：
// CSS Modules 在测试里返回类名本身，方便按类名断言。
const createJestConfig = nextJest({ dir: './' });

/** @type {import('jest').Config} */
const config = {
    testEnvironment: 'jsdom',
    testEnvironmentOptions: {
        url: 'http://board.test',
    },
    testMatch: ['**/__tests__/**/*.(test|spec).(t|j)s?(x)'],
    setupFilesAfterEnv: ['<rootDir>/jest.setup.ts'],
    collectCoverageFrom: ['pages/**/*.{ts,tsx}', 'components/**/*.{ts,tsx}', 'src/**/*.{ts,tsx}'],
};

export default createJestConfig(config);
