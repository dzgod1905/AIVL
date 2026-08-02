"use client";

import { Panel, PanelGroup } from "react-resizable-panels";
import Header from "./Header";
import DiagramPanel from "./DiagramPanel";
import ImagePanel from "./ImagePanel";
import LogPanel from "./LogPanel";
import ResizeHandle from "./ResizeHandle";
import TestcasePanel from "./TestcasePanel";

export default function Workspace() {
    return (
        <div className='h-screen flex flex-col bg-zinc-900'>
            <div className='h-16 shrink-0 border-b border-zinc-700'>
                <Header />
            </div>

            <div className='flex-1 min-h-0'>
                <PanelGroup
                    direction='vertical'
                    className='h-full'
                    autoSaveId='workspace'
                >
                    <Panel defaultSize={35}>
                        <PanelGroup direction='horizontal'>
                            <Panel defaultSize={33}>
                                <DiagramPanel />
                            </Panel>

                            <ResizeHandle direction="horizontal"/>

                            <Panel defaultSize={34}>
                                <LogPanel />
                            </Panel>

                            <ResizeHandle direction="horizontal"/>

                            <Panel defaultSize={33}>
                                <ImagePanel />
                            </Panel>
                        </PanelGroup>
                    </Panel>

                    <ResizeHandle direction="vertical"/>

                    <Panel defaultSize={65}>
                        <TestcasePanel />
                    </Panel>
                </PanelGroup>
            </div>
        </div>
    );
}
