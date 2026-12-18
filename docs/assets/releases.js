// Releases Page Specific JavaScript

document.addEventListener('DOMContentLoaded', function() {
    // Stream selector for release streams
    const streamSelect = document.getElementById('release-stream-select');
    const releaseStreams = document.querySelectorAll('.release-stream');

    // Default to 26.2.x on all environments — it is the current GA release
    const isDev = window.SITE_ENV && window.SITE_ENV.isDev;

    if (streamSelect) {
        streamSelect.addEventListener('change', function() {
            const selectedStream = this.value;
            
            // Hide all streams
            releaseStreams.forEach(stream => {
                stream.style.display = 'none';
                stream.classList.remove('active');
            });
            
            // Show selected stream
            const targetStream = document.querySelector(`[data-stream="${selectedStream}"]`);
            if (targetStream) {
                targetStream.style.display = 'block';
                targetStream.classList.add('active');
            }
        });
    }
    
    // Operator tab switching for component versions (26.0.0 GA)
    // Scoped to avoid matching operator-tab-261 tabs
    const operatorTabs = document.querySelectorAll('[data-operator]');
    const contentComponents = document.getElementById('content-components');
    const aiServicesComponents = document.getElementById('ai-services-components');

    operatorTabs.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabs.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator');
            if (operator === 'content') {
                contentComponents.style.display = 'grid';
                aiServicesComponents.style.display = 'none';
            } else if (operator === 'ai-services') {
                contentComponents.style.display = 'none';
                aiServicesComponents.style.display = 'grid';
            }
        });
    });

    // Operator tab switching for component versions (26.1.0 GA)
    const operatorTabs261 = document.querySelectorAll('[data-operator-261]');
    const contentComponents261 = document.getElementById('content-components-261');
    const aiServicesComponents261 = document.getElementById('ai-services-components-261');
    const wduServicesComponents261 = document.getElementById('wdu-services-components-261');
    const infraComponents261 = document.getElementById('infrastructure-components-261');

    operatorTabs261.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabs261.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-261');
            contentComponents261.style.display = operator === 'content' ? 'grid' : 'none';
            aiServicesComponents261.style.display = operator === 'ai-services' ? 'grid' : 'none';
            if (wduServicesComponents261) {
                wduServicesComponents261.style.display = operator === 'wdu-services' ? 'grid' : 'none';
            }
            infraComponents261.style.display = operator === 'infrastructure' ? 'grid' : 'none';
        });
    });
    // Operator tab switching for component versions (26.0.2 GA / Helm 26.2.0)
    const operatorTabs262 = document.querySelectorAll('[data-operator-262]');
    const contentComponents262 = document.getElementById('content-components-262');
    const aiServicesComponents262 = document.getElementById('ai-services-components-262');
    const wduServicesComponents262 = document.getElementById('wdu-services-components-262');
    const infraComponents262 = document.getElementById('infrastructure-components-262');

    operatorTabs262.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabs262.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-262');
            if (contentComponents262) contentComponents262.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponents262) aiServicesComponents262.style.display = operator === 'ai-services' ? 'grid' : 'none';
            if (wduServicesComponents262) wduServicesComponents262.style.display = operator === 'wdu-services' ? 'grid' : 'none';
            if (infraComponents262) infraComponents262.style.display = operator === 'infrastructure' ? 'grid' : 'none';
        });
    });

    // Operator tab switching for component versions (26.0.1 IF2 / Helm 26.1.2)
    const operatorTabs261If2 = document.querySelectorAll('[data-operator-261if2]');
    const contentComponents261If2 = document.getElementById('content-components-261if2');
    const aiServicesComponents261If2 = document.getElementById('ai-services-components-261if2');
    const wduServicesComponents261If2 = document.getElementById('wdu-services-components-261if2');
    const infraComponents261If2 = document.getElementById('infrastructure-components-261if2');

    operatorTabs261If2.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabs261If2.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-261if2');
            if (contentComponents261If2) contentComponents261If2.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponents261If2) aiServicesComponents261If2.style.display = operator === 'ai-services' ? 'grid' : 'none';
            if (wduServicesComponents261If2) wduServicesComponents261If2.style.display = operator === 'wdu-services' ? 'grid' : 'none';
            if (infraComponents261If2) infraComponents261If2.style.display = operator === 'infrastructure' ? 'grid' : 'none';
        });
    });

    // Operator tab switching for component versions (26.0.1 IF1 / Helm 26.1.1)
    const operatorTabs261If1 = document.querySelectorAll('[data-operator-261if1]');
    const contentComponents261If1 = document.getElementById('content-components-261if1');
    const aiServicesComponents261If1 = document.getElementById('ai-services-components-261if1');
    const wduServicesComponents261If1 = document.getElementById('wdu-services-components-261if1');
    const infraComponents261If1 = document.getElementById('infrastructure-components-261if1');

    operatorTabs261If1.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabs261If1.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-261if1');
            if (contentComponents261If1) contentComponents261If1.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponents261If1) aiServicesComponents261If1.style.display = operator === 'ai-services' ? 'grid' : 'none';
            if (wduServicesComponents261If1) wduServicesComponents261If1.style.display = operator === 'wdu-services' ? 'grid' : 'none';
            if (infraComponents261If1) infraComponents261If1.style.display = operator === 'infrastructure' ? 'grid' : 'none';
        });
    });


    
    // Operator tab switching for component versions (26.0.0 IF6)
    const operatorTabsIf6 = document.querySelectorAll('[data-operator-if6]');
    const contentComponentsIf6 = document.getElementById('content-components-if6');
    const aiServicesComponentsIf6 = document.getElementById('ai-services-components-if6');

    operatorTabsIf6.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabsIf6.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-if6');
            if (contentComponentsIf6) contentComponentsIf6.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponentsIf6) aiServicesComponentsIf6.style.display = operator === 'ai-services' ? 'grid' : 'none';
        });
    });

    // Operator tab switching for component versions (26.0.0 IF5)
    const operatorTabsIf5 = document.querySelectorAll('[data-operator-if5]');
    const contentComponentsIf5 = document.getElementById('content-components-if5');
    const aiServicesComponentsIf5 = document.getElementById('ai-services-components-if5');

    operatorTabsIf5.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabsIf5.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-if5');
            if (contentComponentsIf5) contentComponentsIf5.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponentsIf5) aiServicesComponentsIf5.style.display = operator === 'ai-services' ? 'grid' : 'none';
        });
    });

    // Operator tab switching for component versions (26.0.0 IF4)
    const operatorTabsIf4 = document.querySelectorAll('[data-operator-if4]');
    const contentComponentsIf4 = document.getElementById('content-components-if4');
    const aiServicesComponentsIf4 = document.getElementById('ai-services-components-if4');

    operatorTabsIf4.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabsIf4.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-if4');
            if (contentComponentsIf4) contentComponentsIf4.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponentsIf4) aiServicesComponentsIf4.style.display = operator === 'ai-services' ? 'grid' : 'none';
        });
    });

    // Operator tab switching for component versions (26.0.0 IF3)
    const operatorTabsIf3 = document.querySelectorAll('[data-operator-if3]');
    const contentComponentsIf3 = document.getElementById('content-components-if3');
    const aiServicesComponentsIf3 = document.getElementById('ai-services-components-if3');

    operatorTabsIf3.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabsIf3.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-if3');
            if (contentComponentsIf3) contentComponentsIf3.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponentsIf3) aiServicesComponentsIf3.style.display = operator === 'ai-services' ? 'grid' : 'none';
        });
    });

    // Operator tab switching for component versions (26.0.0 IF2)
    const operatorTabsIf2 = document.querySelectorAll('[data-operator-if2]');
    const contentComponentsIf2 = document.getElementById('content-components-if2');
    const aiServicesComponentsIf2 = document.getElementById('ai-services-components-if2-hist');

    operatorTabsIf2.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabsIf2.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-if2');
            if (contentComponentsIf2) contentComponentsIf2.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponentsIf2) aiServicesComponentsIf2.style.display = operator === 'ai-services' ? 'grid' : 'none';
        });
    });

    // Operator tab switching for component versions (26.0.0 IF1)
    const operatorTabsIf1 = document.querySelectorAll('[data-operator-if1]');
    const contentComponentsIf1 = document.getElementById('content-components-if1');
    const aiServicesComponentsIf1 = document.getElementById('ai-services-components-if1-hist');

    operatorTabsIf1.forEach(tab => {
        tab.addEventListener('click', function(e) {
            e.preventDefault();
            operatorTabsIf1.forEach(t => t.classList.remove('active'));
            this.classList.add('active');

            const operator = this.getAttribute('data-operator-if1');
            if (contentComponentsIf1) contentComponentsIf1.style.display = operator === 'content' ? 'grid' : 'none';
            if (aiServicesComponentsIf1) aiServicesComponentsIf1.style.display = operator === 'ai-services' ? 'grid' : 'none';
        });
    });

    // Smooth scroll to iFix section if hash is present
    if (window.location.hash === '#ifixes') {
        setTimeout(() => {
            const ifixSection = document.querySelector('.ifix-section');
            if (ifixSection) {
                ifixSection.scrollIntoView({ behavior: 'smooth', block: 'start' });
            }
        }, 100);
    }
});

// Made with Bob
