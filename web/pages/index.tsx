import { BasePage } from '@ctrip/nfes';
import React from 'react';
import { BoardPage } from '../components/board/BoardPage';

/** 唯一的页面：看板 */
export default class BoardRoute extends BasePage {
    render() {
        return <BoardPage />;
    }
}
