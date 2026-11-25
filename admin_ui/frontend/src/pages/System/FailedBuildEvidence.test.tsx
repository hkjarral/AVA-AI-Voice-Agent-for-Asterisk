// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import FailedBuildEvidence from './FailedBuildEvidence';

afterEach(cleanup);
const old = '1'.repeat(40);
const target = '2'.repeat(40);
const service = { image: 'sha256:'+'3'.repeat(64), container: '4'.repeat(64), health: 'healthy' };
const before = { head: old, settings_hash: '5'.repeat(64), services: { ai_engine: service } };
const proof = { before, after: {...before, head: target}, settings_match: true, target_on_disk: true, old_services_healthy: true };
it('distinguishes a refused preflight from an image build that reached the target', () => {
    const { rerender } = render(<FailedBuildEvidence stage="resource_preflight" reason="1 GiB available, 2 GiB required." />);
    expect(screen.getByText(/refused before it started/i)).toBeVisible();
    expect(screen.getByText(/1 GiB available/)).toBeVisible();
    rerender(<FailedBuildEvidence stage="docker_failure" reason="An image build failed." evidence={proof} />);
    expect(screen.getByText(/previous containers were still healthy/i)).toBeVisible();
    expect(screen.getByText(/code on disk matched the update target/i)).toBeVisible();
    expect(screen.getByText(/operator configuration matched/i)).toBeVisible();
    expect(screen.getByText('ai_engine')).toBeVisible();
    expect(screen.getByText(/roll back/i)).toBeVisible();
    expect(screen.getByText(/Build Retry is unavailable/i)).toBeVisible();
});
it('shows unavailable evidence for older jobs and does not assert the running version', () => {
    render(<FailedBuildEvidence stage="docker_failure" reason="An image build failed." />);
    expect(screen.getByText(/could not verify/i)).toBeVisible();
    expect(screen.queryByText(/previous containers were still healthy/i)).toBeNull();
});

it('wires the offered evidence action and disables it during another mutation', () => {
    const retry = vi.fn();
    const { rerender } = render(<FailedBuildEvidence stage="docker_failure" reason="An image build failed." evidence={proof} onRetry={retry} />);
    fireEvent.click(screen.getByRole('button', {name: 'Retry the build'}));
    expect(retry).toHaveBeenCalledTimes(1);
    rerender(<FailedBuildEvidence stage="docker_failure" reason="An image build failed." evidence={proof} onRetry={retry} retryDisabled />);
    expect(screen.getByRole('button', {name: 'Retry the build'})).toBeDisabled();
});

it('keeps changed unhealthy and ambiguous runtime separate from failed-build Retry',()=>{
 const retry=vi.fn(),review=vi.fn();
 const {rerender}=render(<FailedBuildEvidence stage="started_unhealthy" reason="Service health failed" runtimeEvidence={{...proof,state:'started_unhealthy'}} evidence={proof} onRetry={retry} onReviewUpdate={review}/>);
 expect(screen.getByText(/New containers started, but a service was unhealthy/)).toBeVisible();
 expect(screen.queryByRole('button',{name:'Retry the build'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'Review a normal update'}));expect(review).toHaveBeenCalledOnce();
 rerender(<FailedBuildEvidence stage="runtime_uncertain" reason="Uncertain" runtimeEvidence={{state:'uncertain'}}/>);
 expect(screen.getByText('The replacement runtime could not be verified.')).toBeVisible();
 expect(screen.queryByText(/New containers started/)).toBeNull();
});

it('shows the server retry limit without suggesting another bound Retry',()=>{
 render(<FailedBuildEvidence stage="docker_failure" reason="An image build failed." evidence={proof} retryReason="Three failed build retries have been recorded. Stop retrying."/>);
 expect(screen.getByText(/Three failed build retries/)).toBeVisible();
 expect(screen.queryByRole('button',{name:'Retry the build'})).toBeNull();
});
