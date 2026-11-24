import { Component, type PropsWithChildren } from 'react';
import { useLocation } from 'react-router-dom';
import ErrorPanel from '../ui/ErrorPanel';

type PageProps = PropsWithChildren<{path:string}>;
type BoundaryState = {path:string; failed:boolean};

class PageBoundary extends Component<PageProps, BoundaryState> {
    state = {path:this.props.path, failed:false};

    static getDerivedStateFromProps(props:PageProps,state:BoundaryState) {
        return props.path===state.path ? null : {path:props.path,failed:false};
    }
    static getDerivedStateFromError() {
        return { failed: true };
    }
    render() {
        if (!this.state.failed) return this.props.children;
        return (
            <section className="space-y-3">
                <ErrorPanel title="This page failed to load" message="Reload this page to try again." />
                <button
                    type="button"
                    onClick={() => window.location.reload()}
                    className="rounded-md border px-3 py-2 text-sm"
                >
                    Reload
                </button>
            </section>
        );
    }
}

export function RoutedPageBoundary({ children }: PropsWithChildren) {
    const { pathname } = useLocation();
    return <PageBoundary path={pathname}>{children}</PageBoundary>;
}
