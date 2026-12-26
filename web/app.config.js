/**
 * NFES 应用配置。结构沿用公司脚手架生成的模板。
 * AppID 用环境变量 APP_ID 覆盖；上线前把默认值换成这个看板前端自己申请到的 AppID。
 */

const os = require('os');
const fs = require('fs');

let env = '';
const envConfig = require('./package.json').config.env;
try {
    if (os.platform() === 'linux') {
        try {
            const results = {};
            const serverConfig = fs.readFileSync('/opt/settings/server.properties');

            serverConfig.toString().replace(/^(.*?)=(.*?)$/gm, function (_, key, value) {
                if (key.toLowerCase() === 'subenv') {
                    value = value.replace(/[^(A-Za-z0-9)]/g, '');
                }
                results[key.toLowerCase()] = value;
            });
            env = results['env'].toLowerCase();
        } catch (e) {
            env = '';
        }
    }

    if (!env) {
        const envMap = {
            FWS: 'fws',
            FAT: 'fws',
            LPT: 'lpt',
            UAT: 'uat',
            PROD: 'prod',
        };
        env = envMap[envConfig.toUpperCase()];
    } else if (env.toLowerCase() === 'fat') {
        env = 'fws';
    }
} catch (e) {
    env = 'prod';
}

module.exports = {
    ///<!--Expression generation area, please do not modify -->
    // appId-start
    AppID: process.env.APP_ID || '100000000',
    // appId-end
    ///<!--Expression generation area, please do not modify-->
    Env: env,
    'vi.ignite': true,
};
